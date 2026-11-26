import time

import pytest
from fastapi.testclient import TestClient

from app.main import app

H = {"X-API-Key": "dev-key"}
GOOD_TOKEN = "APR-7F3K9Q2XAB"


@pytest.fixture()
def client():
    with TestClient(app) as c:
        c.post("/admin/reset", headers=H)
        yield c
        c.post("/admin/reset", headers=H)


def decision(**over):
    body = {"outcome": "approved", "rationale": "Turnover gap explained by the applicant.",
            "decided_by": "UW-101", "approval_token": GOOD_TOKEN}
    body.update(over)
    return body


# ---------------------------------------------------------------- access
def test_health_needs_no_key(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["applications"] == 5


def test_api_key_required(client):
    assert client.get("/los/applications").status_code == 401
    assert client.get("/los/applications", headers={"X-API-Key": "wrong"}).status_code == 401


# ---------------------------------------------------------------- LOS
def test_list_and_get_application(client):
    rows = client.get("/los/applications", headers=H).json()
    assert len(rows) == 5
    one = client.get("/los/applications/LN-2026-0412", headers=H).json()
    assert one["business_name"] == "Kaveri Packaging Pvt Ltd" and one["requested_amount"] == 3200000
    assert client.get("/los/applications/LN-2026-9999", headers=H).status_code == 404


def test_filter_by_stage(client):
    rows = client.get("/los/applications", params={"stage": "documents_missing"}, headers=H).json()
    assert [r["app_id"] for r in rows] == ["LN-2026-0418"]


def test_create_application_and_stage_update(client):
    r = client.post("/los/applications", headers=H, json={
        "customer_id": "CUST-0415", "business_name": "Rao Fresh Foods", "requested_amount": 900000})
    assert r.status_code == 201 and r.json()["app_id"] == "LN-2026-0421" and r.json()["stage"] == "intake"
    r = client.patch("/los/applications/LN-2026-0421/stage", headers=H, json={"stage": "document_check"})
    assert r.json()["stage"] == "document_check"
    assert client.patch("/los/applications/LN-2026-0421/stage", headers=H, json={"stage": "decided"}).status_code == 422
    bad = client.post("/los/applications", headers=H, json={
        "customer_id": "CUST-NOPE", "business_name": "x", "requested_amount": 100000})
    assert bad.status_code == 422
    too_big = client.post("/los/applications", headers=H, json={
        "customer_id": "CUST-0415", "business_name": "x", "requested_amount": 6000000})
    assert too_big.status_code == 422


def test_decision_needs_idempotency_key(client):
    r = client.post("/los/applications/LN-2026-0412/decision", headers=H, json=decision())
    assert r.status_code == 422


def test_decision_rejects_bad_token(client):
    r = client.post("/los/applications/LN-2026-0412/decision", headers={**H, "Idempotency-Key": "k1"},
                    json=decision(approval_token="nope"))
    assert r.status_code == 403
    assert client.get("/los/applications/LN-2026-0412", headers=H).json()["stage"] == "awaiting_decision"


def test_rejection_needs_reason_codes_and_rationale(client):
    h = {**H, "Idempotency-Key": "k2"}
    assert client.post("/los/applications/LN-2026-0412/decision", headers=h,
                       json=decision(outcome="rejected")).status_code == 422
    assert client.post("/los/applications/LN-2026-0412/decision", headers=h,
                       json=decision(rationale="  ")).status_code == 422


def test_approve_then_replay_then_conflict(client):
    h = {**H, "Idempotency-Key": "k3"}
    r1 = client.post("/los/applications/LN-2026-0412/decision", headers=h, json=decision(approved_amount=2800000))
    assert r1.status_code == 201 and r1.json()["approved_amount"] == 2800000
    assert client.get("/los/applications/LN-2026-0412", headers=H).json()["stage"] == "decided"

    replay = client.post("/los/applications/LN-2026-0412/decision", headers=h, json=decision(approved_amount=2800000))
    assert replay.status_code == 200 and replay.headers["Idempotent-Replay"] == "true"
    assert replay.json() == r1.json()

    other_key = client.post("/los/applications/LN-2026-0412/decision", headers={**H, "Idempotency-Key": "k4"},
                            json=decision())
    assert other_key.status_code == 409

    reused = client.post("/los/applications/LN-2026-0412/decision", headers=h, json=decision(rationale="Different."))
    assert reused.status_code == 422

    stored = client.get("/los/applications/LN-2026-0412/decision", headers=H).json()
    assert stored["decided_by"] == "UW-101" and stored["approved_amount"] == 2800000


def test_reject_and_send_back(client):
    r = client.post("/los/applications/LN-2026-0409/decision", headers={**H, "Idempotency-Key": "k5"},
                    json=decision(outcome="rejected", reason_codes=["R-CHEQUE-RETURNS"]))
    assert r.status_code == 201 and r.json()["approved_amount"] is None
    assert client.get("/los/applications/LN-2026-0409/decision", headers=H).json()["reason_codes"] == ["R-CHEQUE-RETURNS"]

    r = client.post("/los/applications/LN-2026-0415/decision", headers={**H, "Idempotency-Key": "k6"},
                    json=decision(outcome="sent_back"))
    assert r.status_code == 201
    app_row = client.get("/los/applications/LN-2026-0415", headers=H).json()
    assert app_row["stage"] == "intake" and app_row["status"] == "sent_back"


def test_cannot_approve_above_requested(client):
    r = client.post("/los/applications/LN-2026-0412/decision", headers={**H, "Idempotency-Key": "k7"},
                    json=decision(approved_amount=9000000))
    assert r.status_code == 422


# ---------------------------------------------------------------- bureau and core banking
def test_bureau_score(client):
    r = client.get("/bureau/scores/CUST-0412", headers=H).json()
    assert r["bureau_score"] == 712 and r["delinquencies_last_12m"] == 1
    assert client.get("/bureau/scores/CUST-NOPE", headers=H).status_code == 404


def test_core_banking_lookup(client):
    r = client.get("/core-banking/customers/CUST-0412/accounts", headers=H).json()
    assert r["relationship_years"] >= 6 and r["accounts"][0]["avg_balance_12m"] == 620000
    assert client.get("/core-banking/customers/CUST-0409/accounts", headers=H).json()["accounts"][1]["account_type"] == "overdraft"
    assert client.get("/core-banking/customers/CUST-0420/kyc", headers=H).json()["status"] == "pending_refresh"
    assert client.get("/core-banking/customers/CUST-NOPE/kyc", headers=H).status_code == 404


# ---------------------------------------------------------------- faults
def test_header_fault_error(client):
    r = client.get("/bureau/scores/CUST-0412", headers={**H, "X-Mock-Fault": "error:503"})
    assert r.status_code == 503
    assert client.get("/bureau/scores/CUST-0412", headers=H).status_code == 200


def test_header_fault_latency(client):
    t0 = time.time()
    r = client.get("/core-banking/customers/CUST-0412/kyc", headers={**H, "X-Mock-Fault": "latency:300"})
    assert r.status_code == 200 and time.time() - t0 >= 0.3


def test_bad_fault_header(client):
    assert client.get("/bureau/scores/CUST-0412", headers={**H, "X-Mock-Fault": "boom"}).status_code == 422


def test_sticky_fault_with_remaining(client):
    r = client.put("/admin/faults/bureau", headers=H, json={"mode": "error", "status_code": 503, "remaining": 2})
    assert r.status_code == 200
    assert client.get("/bureau/scores/CUST-0412", headers=H).status_code == 503
    assert client.get("/bureau/scores/CUST-0412", headers=H).status_code == 503
    assert client.get("/bureau/scores/CUST-0412", headers=H).status_code == 200
    assert client.get("/los/applications", headers=H).status_code == 200  # other services unaffected


def test_timeout_fault_and_clear(client):
    client.put("/admin/faults/los", headers=H, json={"mode": "timeout", "delay_ms": 100})
    assert client.get("/los/applications", headers=H).status_code == 504
    client.delete("/admin/faults", headers=H)
    assert client.get("/los/applications", headers=H).status_code == 200
    assert client.put("/admin/faults/nope", headers=H, json={"mode": "none"}).status_code == 404


def test_reset_restores_seed(client):
    client.post("/los/applications/LN-2026-0412/decision", headers={**H, "Idempotency-Key": "k8"}, json=decision())
    client.post("/admin/reset", headers=H)
    assert client.get("/los/applications/LN-2026-0412", headers=H).json()["stage"] == "awaiting_decision"
