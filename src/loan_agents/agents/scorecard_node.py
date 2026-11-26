"""Risk scorecard step (a tool node, no LLM). The bank's scorecard API is the only source of a score.

- Document-derived inputs missing: the API is NOT called; the file goes back to the documents step.
- Bureau / core banking input missing (dependency down), timeout, 5xx: retried by the client, then the score
  is UNAVAILABLE; the flow continues to the memo clearly marked and the underwriter can RETRY_SCORE.
- Exactly eight numbers are sent (scorecard/schemas.py forbids anything else: no location, no protected
  attributes). The LLM never estimates a score.
"""
from __future__ import annotations

from loan_agents.audit import logger as audit
from loan_agents.common.models import GuardrailResult, ScorecardError, ScorecardErrorType, ScorecardResult
from loan_agents.tools.registry import ToolBox

DOC_INPUTS = {"annual_bank_credits": "annual_bank_credits", "turnover_variance_pct": "gst_vs_bank_q4_pct",
              "cheque_returns_12m": "cheque_returns", "max_gst_filing_delay_days": "max_gst_filing_delay_days"}


def build_features(state: dict) -> tuple[dict, list[str], list[str]]:
    """Returns (features, missing document inputs, missing dependency inputs)."""
    app, intel, pol = state["application"], state["intelligence"], state["policy"]
    m, b = intel.metrics, pol.bureau or {}
    doc_missing = [k for k, attr in DOC_INPUTS.items() if getattr(m, attr) is None]
    dep_missing = [k for k, v in (("bureau_score", b.get("bureau_score")),
                                  ("business_vintage_years", m.relationship_years),
                                  ("avg_balance_12m", m.avg_balance_12m_core)) if v is None]
    if doc_missing or dep_missing:
        return {}, doc_missing, dep_missing
    return {
        "bureau_score": int(b["bureau_score"]),
        "business_vintage_years": float(m.relationship_years),
        "cheque_returns_12m": int(m.cheque_returns),
        "turnover_variance_pct": round(min(100.0, abs(m.gst_vs_bank_q4_pct)), 1),
        "avg_balance_12m": int(m.avg_balance_12m_core),
        "requested_amount": int(app.requested_amount),
        "annual_bank_credits": int(m.annual_bank_credits),
        "max_gst_filing_delay_days": int(m.max_gst_filing_delay_days),
    }, [], []


def run(state: dict) -> dict:
    ref = state["application_ref"]
    features, doc_missing, dep_missing = build_features(state)
    if state["intake"].has_blocking_gaps or doc_missing:
        # Never score an incomplete file: do not call the API, route back to the documents step.
        reason = (f"scorecard not called: inputs missing from the documents {doc_missing}" if doc_missing
                  else "documents incomplete")
        res = ScorecardResult(status="UNAVAILABLE", request_id=f"{ref}-not-called",
                              error=ScorecardError(type=ScorecardErrorType.VALIDATION_ERROR, attempts=0,
                                                   elapsed_ms=0, message=reason))
        ev = [audit.event(ref, "scorecard", "inputs_invalid", status="blocked", detail=reason)]
        return {"scorecard": res, "audit_log": ev, "status": "AWAITING_APPLICANT", "status_reason": reason,
                "guardrails": [GuardrailResult(name="scorecard_inputs", stage="scorecard", passed=False,
                                               action="blocked", detail=reason)]}
    if dep_missing:
        reason = f"scorecard not called: {dep_missing} unavailable from the bureau / core banking"
        res = ScorecardResult(status="UNAVAILABLE", request_id=f"{ref}-not-called",
                              error=ScorecardError(type=ScorecardErrorType.CONNECTION, attempts=0, elapsed_ms=0,
                                                   message=reason))
        ev = [audit.event(ref, "scorecard", "inputs_unavailable", status="degraded", detail=reason)]
        return {"scorecard": res, "audit_log": ev,
                "guardrails": [GuardrailResult(name="scorecard_unavailable", stage="scorecard", passed=False,
                                               action="flagged", detail=reason + "; no score estimated")]}

    tb = ToolBox("scorecard", state.get("tool_calls"))
    attempt = tb.counts.get("scorecard_score", 0) + 1
    request_id = f"{ref}-r{state.get('round', 1)}-a{attempt}"
    res: ScorecardResult = tb.call("scorecard_score", ref, state["application"].customer_id, features, request_id)
    guards = []
    if res.status != "SCORED":
        guards.append(GuardrailResult(
            name="scorecard_unavailable", stage="scorecard", passed=False, action="flagged",
            detail=f"{res.error.type.value} after {res.error.attempts} attempt(s) / {res.error.elapsed_ms} ms; "
                   "memo marked UNAVAILABLE; no score estimated"))
    ev = [audit.event(ref, "scorecard", "score", tool="scorecard_score", inputs=features, outputs=res,
                      status="ok" if res.status == "SCORED" else "degraded",
                      latency_ms=res.error.elapsed_ms if res.error else None,
                      detail=(f"score {res.score} {res.risk_band} ({res.scorecard_version})" if res.status == "SCORED"
                              else f"UNAVAILABLE: {res.error.type.value} {res.error.message[:100]}"))]
    return {"scorecard": res, "tool_calls": tb.counts, "audit_log": ev, "guardrails": guards}
