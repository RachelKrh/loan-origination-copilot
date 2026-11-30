"""Human-in-the-loop nodes, implemented as LangGraph interrupts (cannot be bypassed: the graph
has no edge to the Action agent except through `human_gate`, and the gate validates the
resume payload in code).

- human_gate:      underwriter decision (APPROVE / APPROVE_WITH_CONDITIONS / REJECT / SEND_BACK / RETRY_SCORE)
- await_applicant: staff reviews and sends the drafted document request, then uploads new files
- await_ops:       LOS write failed; ops retries after fixing the dependency
"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from langgraph.types import interrupt

from loan_agents.audit import logger as audit
from loan_agents.auth import get_user
from loan_agents.common.models import GuardrailResult, HumanDecision, HumanDecisionType, Recommendation, RuleStatus
from loan_agents.documents import store

MIN_JUSTIFICATION = 20


def validate_decision(raw: dict, state: dict) -> tuple[HumanDecision | None, str | None]:
    """Returns (decision, None) or (None, reason it was blocked)."""
    try:
        d = HumanDecision.model_validate({**raw, "decided_at": raw.get("decided_at") or datetime.now(timezone.utc)})
    except Exception as e:  # noqa: BLE001
        return None, f"invalid decision payload: {str(e)[:160]}"
    user = get_user(d.approver_id)
    if not user or user["role"] != "underwriter" or d.approver_role != "underwriter":
        return None, f"user '{d.approver_id}' is not an authenticated underwriter"
    pol, memo, sc = state["policy"], state.get("credit_memo"), state.get("scorecard")
    if d.decision == HumanDecisionType.REJECT:
        failing = {f.rule_id: f for f in pol.findings if f.status != RuleStatus.PASS and f.severity.value != "info"}
        by_clause = {f.clause_id: f for f in failing.values()}
        if d.reason_clause_ids and not d.reason_codes:  # CLI / API may pass clause ids directly
            d.reason_codes = [by_clause[c].rule_id if c in by_clause else c for c in d.reason_clause_ids]
        if not d.reason_codes:
            return None, "a rejection must cite at least one policy reason mapped to a clause"
        bad = [r for r in d.reason_codes if r not in failing]
        if bad:
            return None, (f"rejection reason(s) {bad} are not supported by this case's findings "
                          "(the rule passed or does not apply)")
        unverified = [r for r in d.reason_codes if not failing[r].citation_verified]
        if unverified:
            return None, f"rejection reason(s) {unverified} have no verified policy clause in the index"
        d.reason_clause_ids = [failing[r].clause_id for r in d.reason_codes]
    if d.decision in (HumanDecisionType.APPROVE, HumanDecisionType.APPROVE_WITH_CONDITIONS):
        amount = d.approved_amount or state["application"].requested_amount
        if amount > 5_000_000:
            return None, "approved amount exceeds the INR 50 lakh product cap"
        reasons = []
        if pol.recommendation == Recommendation.REJECT:
            reasons.append("rules recommend REJECT")
        if pol.assessed_limit and amount > pol.assessed_limit:
            reasons.append("amount above assessed limit")
        if memo and memo.status != "VERIFIED":
            reasons.append(f"memo {memo.status}")
        if not sc or sc.status != "SCORED":
            reasons.append("score unavailable")
        if (state.get("routing") or {}).get("route") == "LOW_CONFIDENCE":
            reasons.append("routed to you for low confidence")
        if d.decision == HumanDecisionType.APPROVE_WITH_CONDITIONS and not d.conditions:
            return None, "approve with conditions requires at least one condition"
        if reasons:
            if len(d.justification.strip()) < MIN_JUSTIFICATION:
                return None, f"override ({'; '.join(reasons)}) requires a written justification"
            d.is_override = True
        d.approved_amount = amount
    if d.decision == HumanDecisionType.SEND_BACK and not d.justification.strip():
        return None, "send back requires a reason for the applicant request"
    if d.decision in (HumanDecisionType.APPROVE, HumanDecisionType.APPROVE_WITH_CONDITIONS, HumanDecisionType.REJECT):
        # the token exists only because this gate validated the decision; the LOS refuses writes without one
        d.approval_token = "APR-" + secrets.token_hex(6).upper()
    return d, None


def human_gate(state: dict) -> dict:
    ref = state["application_ref"]
    pol, memo, sc = state["policy"], state.get("credit_memo"), state.get("scorecard")
    raw = interrupt({
        "type": "underwriter_decision",
        "application_ref": ref,
        "recommendation": pol.recommendation.value,
        "memo_status": memo.status if memo else None,
        "score_status": sc.status if sc else None,
        "rejectable_clauses": sorted({f.clause_id for f in pol.findings
                                      if f.status != RuleStatus.PASS and f.citation_verified}),
        "routing": state.get("routing"),
    })
    d, err = validate_decision(raw or {}, state)
    if err:
        ev = audit.event(ref, str((raw or {}).get("approver_id", "unknown")), "human_gate_blocked",
                         status="blocked", detail=err)
        return {"status": "AWAITING_UNDERWRITER", "status_reason": f"decision blocked: {err}",
                "audit_log": [ev],
                "guardrails": [GuardrailResult(name="human_gate", stage="human_gate", passed=False,
                                               action="blocked", detail=err)]}
    ev = audit.event(ref, d.approver_id, "human_decision", status="override" if d.is_override else "ok",
                     outputs=d, detail=f"{d.decision.value}"
                     + (f" amount {d.approved_amount:,.0f}" if d.approved_amount else "")
                     + (f" clauses {d.reason_clause_ids}" if d.reason_clause_ids else "")
                     + (f" OVERRIDE: {d.justification[:200]}" if d.is_override else ""))
    upd = {"human_decision": d, "audit_log": [ev], "status": "RUNNING", "status_reason": d.decision.value}
    if d.decision == HumanDecisionType.SEND_BACK:
        intake = state["intake"].model_copy()
        intake.applicant_request_draft = (intake.applicant_request_draft or "Dear Applicant,\n\nPlease share:") + \
            f"\n\nAdditional request from the underwriter: {d.justification}"
        upd |= {"intake": intake, "status": "AWAITING_APPLICANT",
                "status_reason": f"sent back by underwriter: {d.justification[:120]}"}
    return upd


def await_applicant(state: dict) -> dict:
    """Pause until staff has reviewed/sent the request and uploaded the applicant's documents."""
    ref = state["application_ref"]
    raw = interrupt({
        "type": "applicant_documents",
        "application_ref": ref,
        "reason": state.get("status_reason"),
        "request_draft": state["intake"].applicant_request_draft if state.get("intake") else None,
        "gaps": [c.label for c in state["intake"].checklist
                 if c.mandatory and c.status.value != "present"] if state.get("intake") else [],
    }) or {}
    files = raw.get("files") or []
    new_round = state.get("round", 1) + 1
    docs, errors = store.ingest_many(files, ref, new_round)
    known = {d.doc_id for d in state.get("documents", [])}
    merged = state.get("documents", []) + [d for d in docs if d.doc_id not in known]
    ev = audit.event(ref, str(raw.get("sent_by", "staff")), "applicant_documents_received",
                     detail=f"round {new_round}: request reviewed and sent by staff; {len(docs)} file(s) ingested"
                            + (f"; rejected: {errors}" if errors else ""))
    return {"documents": merged, "round": new_round, "status": "RUNNING", "status_reason": "re-running intake",
            "audit_log": [ev], "errors": errors}


def await_ops(state: dict) -> dict:
    ref = state["application_ref"]
    raw = interrupt({"type": "ops_retry", "application_ref": ref,
                     "error": state["los_result"].error if state.get("los_result") else None}) or {}
    ev = audit.event(ref, str(raw.get("user", "ops")), "ops_retry_los_write", detail="retry requested")
    return {"status": "RUNNING", "status_reason": "retrying LOS write", "audit_log": [ev]}
