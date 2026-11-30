"""Tool allow-list per agent, typed inputs and call limits enforced in code.

Agents get a ToolBox, never raw functions or URLs. A call outside the agent's allow-list raises
ToolNotAllowed; exceeding the per-application tool budget raises LimitExceeded.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field, field_validator

from loan_agents.common.settings import get_settings
from loan_agents.guardrails.limits import LimitExceeded
from loan_agents.tools import enterprise

REF_RE = re.compile(r"^LN-\d{4}-\d{4}$")
CUST_RE = re.compile(r"^CUST-\d{4}$")
MAX_FACILITY = 5_000_000


TOOL_TARGET = {
    "los_get_application": "Loan Origination System (LOS)", "los_write_decision": "Loan Origination System (LOS)",
    "los_get_decision": "Loan Origination System (LOS)", "los_update_stage": "Loan Origination System (LOS)",
    "bureau_score": "Credit bureau", "core_banking_accounts": "Core banking", "core_banking_kyc": "Core banking",
    "scorecard_score": "Risk scorecard",
}


def _record_outcome(sp, tool: str, result) -> dict:
    """Attach the bank system and the response to the span; a failed call is marked as an error.
    Returns the same details for the structured log."""
    from opentelemetry.trace import Status, StatusCode
    ok = bool(getattr(result, "ok", getattr(result, "status", "") == "SCORED"))
    sp.set_attribute("target.system", TOOL_TARGET.get(tool, "unknown"))
    sp.set_attribute("ok", ok)
    err = getattr(result, "error", None)               # scorecard result carries its error here
    attempts = getattr(result, "attempts", None) or (getattr(err, "attempts", None) if err else None)
    status = getattr(result, "last_http_status", None) or (getattr(err, "last_http_status", None) if err else None)
    kind = getattr(result, "error_type", None) or (getattr(err, "type", None) if err else None)
    if attempts is not None:
        sp.set_attribute("attempts", len(attempts) if isinstance(attempts, list) else int(attempts))
    if status:
        sp.set_attribute("http.status_code", int(status))
    if kind:
        sp.set_attribute("error.type", getattr(kind, "value", str(kind)))
    if not ok:
        sp.set_status(Status(StatusCode.ERROR, getattr(kind, "value", "call failed")))
    return {"target": TOOL_TARGET.get(tool, "unknown"), "ok": ok,
            "attempts": len(attempts) if isinstance(attempts, list) else (int(attempts) if attempts is not None else None),
            "http_status": int(status) if status else None,
            "error_type": getattr(kind, "value", str(kind)) if kind else None}


class ToolNotAllowed(PermissionError):
    pass


class LosDecisionPayload(BaseModel):
    """Typed input for the only credit-decision write tool (matches POST /los/applications/{id}/decision)."""
    outcome: Literal["approved", "rejected"]
    rationale: str = Field(min_length=1, max_length=4000)
    conditions: str | None = Field(default=None, max_length=2000)
    approved_amount: int | None = Field(default=None, gt=0, le=MAX_FACILITY)
    reason_codes: list[str] = Field(default_factory=list, max_length=20)   # clause-mapped rule ids
    decided_by: str = Field(min_length=1)
    approval_token: str

    @field_validator("approval_token")
    @classmethod
    def _token(cls, v):
        if not v.startswith("APR-") or len(v) < 12:
            raise ValueError("an approval token issued by the human gate is required")
        return v


def _ref(ref: str) -> str:
    if not REF_RE.match(ref or ""):
        raise ValueError(f"invalid application id {ref!r}")
    return ref


def _cust(cid: str) -> str:
    if not CUST_RE.match(cid or ""):
        raise ValueError(f"invalid customer id {cid!r}")
    return cid


def _scorecard(app_id: str, customer_id: str, features: dict, request_id: str):
    from loan_agents.scorecard.client import ScorecardClient
    return ScorecardClient().score(_ref(app_id), _cust(customer_id), features, request_id)


STAGES = {"intake", "documents_missing", "document_check", "policy_check", "risk_scoring",
          "memo_drafting", "memo_ready", "awaiting_decision"}


def _stage(ref: str, stage: str):
    if stage not in STAGES:
        raise ValueError(f"stage {stage!r} not allowed (decisions go through los_write_decision)")
    return enterprise.los_update_stage(_ref(ref), stage)


TOOLS: dict[str, Callable[..., Any]] = {
    "los_get_application": lambda ref: enterprise.los_get_application(_ref(ref)),
    "los_update_stage": _stage,
    "bureau_score": lambda cid: enterprise.bureau_score(_cust(cid)),
    "core_banking_accounts": lambda cid: enterprise.core_banking_accounts(_cust(cid)),
    "core_banking_kyc": lambda cid: enterprise.core_banking_kyc(_cust(cid)),
    "scorecard_score": _scorecard,
    "los_write_decision": lambda ref, payload, key: enterprise.los_write_decision(
        _ref(ref), LosDecisionPayload.model_validate(payload).model_dump(), key),
    "los_get_decision": lambda ref: enterprise.los_get_decision(_ref(ref)),
}

ALLOW: dict[str, set[str]] = {
    "loader": {"los_get_application"},
    "intake": set(),
    "doc_intel": {"core_banking_accounts", "core_banking_kyc"},
    "policy": {"bureau_score"},
    "scorecard": {"scorecard_score"},
    "memo": set(),
    "action": {"los_write_decision", "los_get_decision"},
    "sync": {"los_update_stage"},
}


class ToolBox:
    def __init__(self, agent: str, tool_calls: dict[str, int] | None) -> None:
        self.agent = agent
        self.counts = dict(tool_calls or {})
        self.trace: list[dict] = []

    def call(self, tool: str, *args, **kwargs):
        if tool not in ALLOW.get(self.agent, set()):
            raise ToolNotAllowed(f"agent '{self.agent}' may not call '{tool}'")
        cap = get_settings().max_tool_calls
        total = sum(self.counts.values()) + 1
        if total > cap:
            raise LimitExceeded("max_tool_calls", total, cap)
        self.counts[tool] = self.counts.get(tool, 0) + 1
        t0 = time.monotonic()
        from loan_agents.observability import span
        with span(f"tool:{tool}", agent=self.agent) as sp:
            result = TOOLS[tool](*args, **kwargs)
            details = _record_outcome(sp, tool, result)
        ok = getattr(result, "ok", None)
        if ok is None and hasattr(result, "status"):
            ok = result.status == "SCORED"
        ms = int((time.monotonic() - t0) * 1000)
        self.trace.append({"tool": tool, "ok": ok, "ms": ms})
        logging.getLogger("loan_agents.tools").log(
            logging.INFO if ok else logging.WARNING, "bank call %s %s", tool, "succeeded" if ok else "failed",
            extra={"event": "tool_call", "tool": tool, "latency_ms": ms, **details})
        return result
