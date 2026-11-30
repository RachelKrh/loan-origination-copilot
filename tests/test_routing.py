"""Confidence routing (a low-confidence case goes to a person with the reasons) and the alert webhook."""
from conftest import fault
from loan_agents import service
from test_workbench import api  # noqa: F401  (fixture: the workbench API over TestClient)

KAVERY = "LN-2026-0018"      # clean file: routed STANDARD
OUTAGE = "LN-2026-0030"      # risk score unavailable: routed LOW_CONFIDENCE


def test_clean_case_is_standard(workspace):
    v = service.start(KAVERY)
    assert v.values["routing"]["route"] == "STANDARD" and v.values["routing"]["reasons"] == []


def test_unavailable_score_routes_to_a_person_with_reasons(workspace, services, uw):
    fault(services, "scorecard", {"mode": "error", "status_code": 503})
    v = service.start(OUTAGE)
    fault(services, "scorecard", None)
    r = v.values["routing"]
    assert r["route"] == "LOW_CONFIDENCE" and r["score"] == 0.0
    assert "risk score unavailable" in r["reasons"]
    assert v.waiting_for == "underwriter_decision"        # routed to a person, never decided by the system
    # the low-confidence flag makes an approval an override: it needs a written justification
    v = service.decide_as(OUTAGE, uw, "APPROVE", justification="")
    assert "requires a written justification" in v.status_reason and "low confidence" in v.status_reason


def test_alert_webhook_needs_the_token_and_shows_on_quality(api, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ALERTS_WEBHOOK_TOKEN", "test-alert-token")
    body = {"alerts": [{"status": "firing", "labels": {"alertname": "risk_scorecard"},
                        "annotations": {"summary": "scorecard failing"}}]}
    assert api.post("/api/alerts/webhook", json=body).status_code == 401
    assert api.post("/api/alerts/webhook", json=body,
                    headers={"Authorization": "Bearer wrong"}).status_code == 401
    r = api.post("/api/alerts/webhook", json=body, headers={"Authorization": "Bearer test-alert-token"})
    assert r.status_code == 200 and r.json()["received"] == 1
    q = api.get("/api/quality", headers=api.login("uw-01")).json()
    assert any(a["service"] == "alert:risk_scorecard" and a["status"] == "degraded" for a in q["alerts"])
