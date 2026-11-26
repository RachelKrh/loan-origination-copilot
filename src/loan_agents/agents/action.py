"""Action agent: the ONLY component that writes a credit decision to the LOS, and only after the human gate.

Typed payload (LosDecisionPayload), the gate-issued approval token, an idempotency key and read-back
verification. Never contacts the customer. Deterministic: there is nothing for an LLM to decide here.
"""
from __future__ import annotations

from loan_agents.audit import logger as audit
from loan_agents.common.models import HumanDecisionType, LosWriteResult
from loan_agents.tools.registry import ToolBox

WRITABLE = {HumanDecisionType.APPROVE, HumanDecisionType.APPROVE_WITH_CONDITIONS, HumanDecisionType.REJECT}


class GateBypassAttempt(RuntimeError):
    pass


def rejection_reasons(pol, rule_ids: list[str]) -> list[dict]:
    """The written policy behind each rejection reason (kept in state and shown to the underwriter)."""
    return [{"rule_id": f.rule_id, "clause_id": f.clause_id, "finding": f.description, "status": f.status.value,
             "actual": f.actual, "threshold": f.threshold, "quoted_text": f.quoted_text, "page": f.page,
             "section": f.section_title, "policy_version": f.policy_version, "citation_verified": f.citation_verified}
            for f in pol.findings if f.rule_id in rule_ids]


def payload(state: dict) -> dict:
    d, pol = state["human_decision"], state["policy"]
    reasons = []
    if d.decision == HumanDecisionType.REJECT:
        reasons = [f"{r.rule_id} (policy section {r.clause_id})" for r in pol.findings if r.rule_id in d.reason_codes]
    rationale = d.justification.strip() or f"{d.decision.value} by {d.approver_id}"
    return {"outcome": "rejected" if d.decision == HumanDecisionType.REJECT else "approved",
            "rationale": rationale[:4000],
            "conditions": "; ".join(d.conditions) or None,
            "approved_amount": int(d.approved_amount) if d.approved_amount and d.decision != HumanDecisionType.REJECT else None,
            "reason_codes": reasons, "decided_by": d.approver_id, "approval_token": d.approval_token or ""}


def run(state: dict) -> dict:
    ref = state["application_ref"]
    d = state.get("human_decision")
    if d is None or d.decision not in WRITABLE or d.approver_role != "underwriter" or not d.approval_token:
        raise GateBypassAttempt("LOS write attempted without a validated underwriter decision and approval token")
    memo = state["credit_memo"]
    key = f"{ref}:r{state.get('round', 1)}:m{memo.version}:{d.decision.value}:{d.approval_token[-6:]}"
    body = payload(state)
    tb = ToolBox("action", state.get("tool_calls"))
    out = tb.call("los_write_decision", ref, body, key)
    if not out.ok:
        res = LosWriteResult(status="FAILED", idempotency_key=key,
                             error=f"{out.error_type.value if out.error_type else 'error'}: {out.message[:160]}")
        ev = audit.event(ref, "action", "los_write", tool="los_write_decision", status="failed",
                         detail=res.error, latency_ms=out.elapsed_ms)
        return {"los_result": res, "tool_calls": tb.counts, "audit_log": [ev], "status": "NEEDS_HUMAN",
                "status_reason": "LOS write failed; safe to retry (idempotent)"}
    replay = (out.json or {}).get("decided_at") and out.last_http_status == 200
    back = tb.call("los_get_decision", ref)
    verified = bool(back.ok and back.json.get("outcome") == body["outcome"]
                    and back.json.get("decided_by") == body["decided_by"]
                    and back.json.get("approval_token") == body["approval_token"])
    rec_id = f"{ref}/decision@{(out.json or {}).get('decided_at', '?')}"
    res = LosWriteResult(status="ALREADY_WRITTEN" if replay else "WRITTEN", idempotency_key=key,
                         los_record_id=rec_id, verified=verified,
                         error=None if verified else "read-back did not match")
    ev = audit.event(ref, "action", "los_write", tool="los_write_decision", outputs=res,
                     status="ok" if verified else "unverified", latency_ms=out.elapsed_ms,
                     detail=f"{body['outcome']} written to LOS; read-back verified={verified}; key {key}")
    return {"los_result": res, "tool_calls": tb.counts, "audit_log": [ev],
            "status": "WRITTEN_TO_LOS" if verified else "NEEDS_HUMAN",
            "status_reason": f"decision {d.decision.value} recorded in the LOS" if verified
            else "LOS write not verified by read-back"}
