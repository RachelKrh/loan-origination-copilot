"""Application service shared by the CLI and the underwriter workbench backend.

One LangGraph thread per application (thread_id = LOS app_id). Resuming an interrupt requires the right
role: staff (underwriter / analyst) for applicant documents, an authenticated underwriter for decisions.
Every call can stream the state after each node to `on_update(ref, state, node)` (the workbench uses it to
keep copilot.db current while the agents run).
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from langgraph.types import Command

from loan_agents import graph
from loan_agents.audit import logger as audit
from loan_agents.auth import authenticate
from loan_agents.documents import store

OnUpdate = Callable[[str, dict, str | None], None]


class AuthError(PermissionError):
    pass


@dataclass
class View:
    application_ref: str
    exists: bool
    status: str | None = None
    status_reason: str | None = None
    waiting_for: str | None = None        # underwriter_decision | applicant_documents | ops_retry | None
    interrupt: dict | None = None
    values: dict = field(default_factory=dict)
    next_node: str | None = None


def _cfg(ref: str) -> dict:
    return {"configurable": {"thread_id": ref}, "recursion_limit": 60}


def view(ref: str) -> View:
    st = graph.get_app().get_state(_cfg(ref))
    if not st.values:
        return View(ref, False)
    intr = None
    for t in st.tasks:
        if t.interrupts:
            intr = t.interrupts[0].value
    return View(ref, True, st.values.get("status"), st.values.get("status_reason"),
                intr.get("type") if intr else None, intr, st.values, st.next[0] if st.next else None)


def _drive(ref: str, inp, on_update: OnUpdate | None) -> View:
    from loan_agents.observability import span
    log = logging.getLogger("loan_agents.run")
    from loan_agents.logs import application_context
    log.info("copilot run started", extra={"event": "run_start", "application_ref": ref})
    with application_context(ref), span("copilot.run", application_ref=ref, resumed=isinstance(inp, Command)):
        v = _drive_graph(ref, inp, on_update)
    log.log(logging.ERROR if v.status in ("NEEDS_HUMAN", "FAILED") else logging.INFO,
            "copilot run stopped: %s", v.status_reason or v.status,
            extra={"event": "run_end", "application_ref": ref, "status": v.status})
    return v


def _drive_graph(ref: str, inp, on_update: OnUpdate | None) -> View:
    app = graph.get_app()
    if on_update is None:
        app.invoke(inp, _cfg(ref))
    else:
        for state in app.stream(inp, _cfg(ref), stream_mode="values"):
            nxt = app.get_state(_cfg(ref)).next
            on_update(ref, state, nxt[0] if nxt else None)
    v = view(ref)
    if on_update is not None:
        on_update(ref, v.values, None)
    return v


def start(ref: str, files: list[str | Path] | None = None, fresh: bool = True,
          on_update: OnUpdate | None = None) -> View:
    if fresh:
        reset(ref)
    files = [str(f) for f in (files if files is not None else store.dossier_files(ref))]
    return _drive(ref, {"application_ref": ref, "pending_documents": files, "steps": 0, "tool_calls": {},
                        "llm_tokens": 0, "started_at": time.time()}, on_update)


def _resume(ref: str, value: dict, on_update: OnUpdate | None = None) -> View:
    return _drive(ref, Command(resume=value, update={"started_at": time.time()}), on_update)


def submit_documents(ref: str, files: list[str | Path] | None, staff_user: str,
                     on_update: OnUpdate | None = None) -> View:
    v = view(ref)
    if v.waiting_for != "applicant_documents":
        raise ValueError(f"{ref} is not waiting for applicant documents (waiting for {v.waiting_for})")
    files = [str(f) for f in (files if files is not None else store.demo_upload_files(ref))]
    return _resume(ref, {"files": files, "sent_by": staff_user}, on_update)


def _turnaround_hours(v: View) -> float | None:
    """Hours from the LOS submission time to now (the decision time). None if the record has no date."""
    app = v.values.get("application")
    sub = getattr(app, "submitted_at", None)
    if not sub:
        return None
    try:
        start = datetime.fromisoformat(sub)
    except ValueError:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    return round((datetime.now(timezone.utc) - start).total_seconds() / 3600, 2)


def decide_as(ref: str, user: dict, decision: str, *, approved_amount: float | None = None,
              conditions: list[str] | None = None, justification: str = "",
              reason_codes: list[str] | None = None, reason_clause_ids: list[str] | None = None,
              on_update: OnUpdate | None = None) -> View:
    """`user` must already be authenticated (workbench session or CLI password)."""
    if user.get("role") != "underwriter":
        audit.event(ref, user.get("user_id", "?"), "decision_denied", status="blocked",
                    detail=f"role '{user.get('role')}' may not record credit decisions")
        raise AuthError(f"role '{user.get('role')}' may not approve, reject or send back")
    v = view(ref)
    if v.waiting_for != "underwriter_decision":
        raise ValueError(f"{ref} is not waiting for an underwriter decision (waiting for {v.waiting_for})")
    logging.getLogger("loan_agents.decision").info(
        "decision submitted: %s", decision,
        extra={"event": "decision", "application_ref": ref, "decision": decision, "approver": user["user_id"],
               "turnaround_hours": _turnaround_hours(v)})
    return _resume(ref, {"decision": decision, "approver_id": user["user_id"], "approver_role": user["role"],
                         "approved_amount": approved_amount, "conditions": conditions or [],
                         "justification": justification, "reason_codes": reason_codes or [],
                         "reason_clause_ids": reason_clause_ids or [],
                         "decided_at": datetime.now(timezone.utc).isoformat()}, on_update)


def decide(ref: str, user_id: str, password: str, decision: str, **kw) -> View:
    user = authenticate(user_id, password)
    if not user:
        audit.event(ref, user_id, "login_failed", status="blocked", detail="authentication failed")
        raise AuthError("authentication failed")
    return decide_as(ref, {"user_id": user_id, **user}, decision, **kw)


def retry_write(ref: str, user: str = "ops", on_update: OnUpdate | None = None) -> View:
    v = view(ref)
    if v.waiting_for != "ops_retry":
        raise ValueError(f"{ref} is not waiting for an ops retry")
    return _resume(ref, {"user": user}, on_update)


def reset(ref: str) -> None:
    graph.saver().delete_thread(ref)
    store.clear(ref)
    audit.clear(ref)


def applications() -> list[str]:
    return sorted(store.application_index())


STAGE_LABELS = {
    "load": "Load application + Document Store", "intake": "Intake agent",
    "await_applicant": "Applicant documents (staff)", "doc_intel": "Document Intelligence agent",
    "policy": "Policy agent (rules + RAG)", "scorecard": "Risk scorecard (tool)", "memo": "Credit memo agent",
    "human_gate": "Underwriter gate", "action": "Action agent (LOS write)", "await_ops": "Ops retry",
}
_APPEND_ONLY = {"audit_log", "guardrails", "errors"}
_BOOKKEEPING = {"steps", "tool_calls", "llm_tokens", "started_at", "pending_documents"}


@dataclass
class StageRun:
    """One executed node, reconstructed from the LangGraph checkpoint history."""
    index: int
    node: str
    label: str
    round: int | None
    finished_at: str
    outputs: dict                     # state keys this stage changed -> new value
    guardrails: list = field(default_factory=list)
    events: list = field(default_factory=list)   # AuditEvents written by this stage
    latency_ms: int | None = None
    pending: bool = False             # the stage is paused at an interrupt (waiting for a person)


def trace(ref: str) -> list[StageRun]:
    """Output of every stage, in order, across rounds (diff of consecutive checkpoints)."""
    hist = list(graph.get_app().get_state_history(_cfg(ref)))[::-1]
    runs: list[StageRun] = []
    for prev, cur in zip(hist, hist[1:]):
        if not prev.next or prev.next[0].startswith("__"):
            continue
        node = prev.next[0]
        pv, cv = prev.values, cur.values
        changed = {k: v for k, v in cv.items() if k not in _APPEND_ONLY | _BOOKKEEPING and pv.get(k) != v}
        new = {k: (cv.get(k) or [])[len(pv.get(k) or []):] for k in _APPEND_ONLY}
        step_ev = [e for e in new["audit_log"] if e.step.startswith("step:")]
        if new["errors"]:
            changed["errors"] = new["errors"]
        runs.append(StageRun(len(runs) + 1, node, STAGE_LABELS.get(node, node), cv.get("round"),
                             cur.created_at, changed, new["guardrails"],
                             [e for e in new["audit_log"] if not e.step.startswith("step:")],
                             step_ev[-1].latency_ms if step_ev else None))
    if hist and hist[-1].next and not hist[-1].next[0].startswith("__"):
        node = hist[-1].next[0]
        runs.append(StageRun(len(runs) + 1, node, STAGE_LABELS.get(node, node), hist[-1].values.get("round"),
                             hist[-1].created_at, {}, pending=True))
    return runs
