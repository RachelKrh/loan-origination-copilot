r"""LangGraph orchestrator (code, not an LLM supervisor).

load (LOS + Document Store) -> intake -(gaps)-> await_applicant -> intake ...
              \-(complete)-> doc_intel -> policy -> scorecard -(inputs missing)-> await_applicant
                                                          \-> memo -> confidence -> human_gate
human_gate: APPROVE / APPROVE_WITH_CONDITIONS / REJECT -> action -> END (or await_ops on failure)
            SEND_BACK -> await_applicant      RETRY_SCORE -> scorecard -> memo -> human_gate
            invalid decision -> human_gate (re-asks)
Any node error or limit breach -> status NEEDS_HUMAN -> END.
"""
from __future__ import annotations

import logging
import sqlite3
import time
from typing import Callable

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.errors import GraphBubbleUp
from langgraph.graph import END, START, StateGraph

from loan_agents.agents import action, doc_intel, human, intake, memo, policy, scorecard_node
from loan_agents import observability as obs
from loan_agents.audit import logger as audit
from loan_agents.common import models
from loan_agents.common.models import ApplicationInfo, GuardrailResult, HumanDecisionType
from loan_agents.common.settings import get_settings
from loan_agents.common.state import OrchestratorState
from loan_agents.documents import store
from loan_agents.guardrails import confidence as confidence_gate
from loan_agents.guardrails import limits
from loan_agents.tools.registry import ToolBox


def load(state: dict) -> dict:
    ref = state["application_ref"]
    tb = ToolBox("loader", state.get("tool_calls"))
    out = tb.call("los_get_application", ref)
    if not out.ok:
        raise RuntimeError(f"LOS application lookup failed: {out.error_type} {out.message[:100]}")
    j = out.json
    app = ApplicationInfo(application_ref=j["app_id"], customer_id=j["customer_id"], business_name=j["business_name"],
                          product=j.get("product", "working_capital_loan"), requested_amount=j["requested_amount"],
                          tenor_months=j.get("tenor_months", 12), submitted_at=j.get("submitted_at"))
    docs, errors = store.ingest_many(state.get("pending_documents") or [], ref, 1)
    ev = audit.event(ref, "orchestrator", "load_application", tool="los_get_application",
                     detail=f"{len(docs)} document(s) ingested; "
                            f"PII masked: {sum(sum(d.pii_masked.values()) for d in docs)} item(s); "
                            f"injection suspected in {sum(d.injection_suspected for d in docs)}")
    guards = [GuardrailResult(name="pii", stage="document_store", passed=True, action="masked",
                              detail=f"{d.filename}: {d.pii_masked}") for d in docs if d.pii_masked]
    guards += [GuardrailResult(name="injection", stage="document_store", passed=False, action="flagged",
                               detail=f"{d.filename}: {d.injection_matches[:3]}") for d in docs if d.injection_suspected]
    return {"application": app, "documents": docs, "round": 1, "status": "RUNNING", "pending_documents": [],
            "tool_calls": tb.counts, "audit_log": [ev], "guardrails": guards, "errors": errors}


def _log_node(name: str, ref: str, state: dict, upd: dict, steps: int, t0: float) -> None:
    status = upd.get("status", state.get("status"))
    blocked = name == "human_gate" and str(upd.get("status_reason", "")).startswith("decision blocked")
    level = logging.ERROR if status in ("NEEDS_HUMAN", "FAILED") else \
        logging.WARNING if (upd.get("errors") or blocked) else logging.INFO
    logging.getLogger("loan_agents.workflow").log(
        level, "node %s finished with status %s", name, status,
        extra={"event": "decision_blocked" if blocked else "node", "application_ref": ref, "node": name, "step": steps,
               "round": state.get("round", 1), "latency_ms": int((time.monotonic() - t0) * 1000), "status": status})


def wrap(name: str, fn: Callable[[dict], dict]) -> Callable[[dict], dict]:
    def run(state: dict) -> dict:
        steps = state.get("steps", 0) + 1
        t0 = time.monotonic()
        ref = state.get("application_ref", "?")
        with obs.span(f"node:{name}", application_ref=ref, round=state.get("round", 1), step=steps):
            upd = _run(state, steps, t0, ref)
            _log_node(name, ref, state, upd, steps, t0)
            return upd

    def _run(state: dict, steps: int, t0: float, ref: str) -> dict:
        try:
            limits.check({**state, "steps": steps})
            upd = fn(state) or {}
        except GraphBubbleUp:  # interrupts must propagate to LangGraph
            raise
        except limits.LimitExceeded as e:
            ev = audit.event(ref, "orchestrator", name, status="limit", detail=str(e))
            upd = {"status": "NEEDS_HUMAN", "status_reason": str(e), "audit_log": [ev],
                   "guardrails": [GuardrailResult(name="limits", stage=name, passed=False, action="blocked",
                                                  detail=str(e))]}
        except Exception as e:  # noqa: BLE001 - fail safe to a person, never guess
            ev = audit.event(ref, "orchestrator", name, status="error", detail=f"{type(e).__name__}: {e}")
            upd = {"status": "NEEDS_HUMAN", "status_reason": f"{name} failed: {type(e).__name__}: {str(e)[:160]}",
                   "audit_log": [ev], "errors": [f"{name}: {type(e).__name__}: {str(e)[:300]}"]}
        upd["steps"] = steps
        upd.setdefault("audit_log", [])
        upd["audit_log"] = upd["audit_log"] + [audit.event(ref, "orchestrator", f"step:{name}",
                                                           latency_ms=int((time.monotonic() - t0) * 1000),
                                                           detail=f"status {upd.get('status', state.get('status'))}")]
        return upd
    return run


def _halted(state) -> bool:
    return state.get("status") in ("NEEDS_HUMAN", "FAILED")


def after_intake(state) -> str:
    if _halted(state):
        return END
    return "await_applicant" if state["intake"].has_blocking_gaps else "doc_intel"


def after_scorecard(state) -> str:
    if _halted(state):
        return END
    return "await_applicant" if state.get("status") == "AWAITING_APPLICANT" else "memo"


def after_gate(state) -> str:
    if _halted(state):
        return END
    if state.get("status") == "AWAITING_UNDERWRITER":  # blocked decision: ask again
        return "human_gate"
    d = state["human_decision"].decision
    if d == HumanDecisionType.SEND_BACK:
        return "await_applicant"
    if d == HumanDecisionType.RETRY_SCORE:
        return "scorecard"
    return "action"


def after_action(state) -> str:
    lr = state.get("los_result")
    if lr and lr.status == "FAILED":
        return "await_ops"
    return END


def linear(next_node: str):
    return lambda state: END if _halted(state) else next_node


def build() -> StateGraph:
    g = StateGraph(OrchestratorState)
    for name, fn in [("load", load), ("intake", intake.run), ("await_applicant", human.await_applicant),
                     ("doc_intel", doc_intel.run), ("policy", policy.run), ("scorecard", scorecard_node.run),
                     ("memo", memo.run), ("confidence", confidence_gate.run),
                     ("human_gate", human.human_gate), ("action", action.run),
                     ("await_ops", human.await_ops)]:
        g.add_node(name, wrap(name, fn))
    g.add_edge(START, "load")
    g.add_conditional_edges("load", linear("intake"), ["intake", END])
    g.add_conditional_edges("intake", after_intake, ["await_applicant", "doc_intel", END])
    g.add_conditional_edges("await_applicant", linear("intake"), ["intake", END])
    g.add_conditional_edges("doc_intel", linear("policy"), ["policy", END])
    g.add_conditional_edges("policy", linear("scorecard"), ["scorecard", END])
    g.add_conditional_edges("scorecard", after_scorecard, ["await_applicant", "memo", END])
    g.add_conditional_edges("memo", linear("confidence"), ["confidence", END])
    g.add_conditional_edges("confidence", linear("human_gate"), ["human_gate", END])
    g.add_conditional_edges("human_gate", after_gate, ["human_gate", "await_applicant", "scorecard", "action", END])
    g.add_conditional_edges("action", after_action, ["await_ops", END])
    g.add_conditional_edges("await_ops", linear("action"), ["action", END])
    return g


MODEL_TYPES = [("loan_agents.common.models", n) for n in dir(models)
               if isinstance(getattr(models, n), type) and getattr(getattr(models, n), "__module__", "") == models.__name__]

_compiled = None
_saver: SqliteSaver | None = None


def saver() -> SqliteSaver:
    global _saver
    if _saver is None:
        p = get_settings().checkpoint_db
        p.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(p), check_same_thread=False)
        _saver = SqliteSaver(conn, serde=JsonPlusSerializer(allowed_msgpack_modules=MODEL_TYPES))
    return _saver


def get_app():
    global _compiled
    if _compiled is None:
        _compiled = build().compile(checkpointer=saver())
    return _compiled


def reset_singletons() -> None:
    global _compiled, _saver
    _compiled, _saver = None, None
