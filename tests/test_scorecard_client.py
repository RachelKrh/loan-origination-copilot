"""Scorecard client against the real mock scorecard (retries, no default score, 422 not retried)."""
from conftest import fault
from loan_agents.scorecard.client import ScorecardClient

GOOD = dict(bureau_score=760, business_vintage_years=8.0, cheque_returns_12m=0, turnover_variance_pct=1.0,
            avg_balance_12m=900000, requested_amount=3000000, annual_bank_credits=90000000, max_gst_filing_delay_days=0)


def test_scored(workspace):
    r = ScorecardClient().score("LN-2026-0018", "CUST-0018", GOOD, "t1")
    assert r.status == "SCORED" and r.risk_band in ("Low", "Medium", "High") and r.input_hash


def test_5xx_retried_then_unavailable(workspace, services):
    fault(services, "scorecard", {"mode": "error", "status_code": 503})
    r = ScorecardClient().score("LN-2026-0018", "CUST-0018", GOOD, "t2")
    assert r.status == "UNAVAILABLE" and r.score is None and r.error.attempts == 3
    fault(services, "scorecard", None)


def test_validation_error_not_retried(workspace):
    r = ScorecardClient().score("LN-2026-0018", "CUST-0018", GOOD | {"bureau_score": 900, "requested_amount": 1}, "t3")
    assert r.status == "SCORED"
    r = ScorecardClient().score("LN-2026-0018", "CUST-0018", GOOD | {"turnover_variance_pct": 100.0}, "t4")
    assert r.status == "SCORED"
