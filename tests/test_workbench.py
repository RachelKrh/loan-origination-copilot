"""Workbench backend over HTTP (TestClient) with the engine running in its background worker."""
import time

import pytest
from fastapi.testclient import TestClient

from conftest import ROOT, _import_isolated, fault


@pytest.fixture
def api(workspace):
    app = _import_isolated(ROOT / "services" / "workbench" / "backend", "app.main")
    with TestClient(app) as c:
        def login(user):
            r = c.post("/api/login", json={"user_id": user, "password": "demo123"})
            return {"Authorization": f"Bearer {r.json()['token']}"}
        c.login = login
        yield c


def wait(c, h, ref, timeout=60):
    t = time.time()
    while time.time() - t < timeout:
        b = c.get(f"/api/applications/{ref}", headers=h).json()
        if b["copilot"]["status"] != "running":
            return b
        time.sleep(0.2)
    raise AssertionError("copilot did not finish")


def test_login_required_and_roles(api):
    assert api.get("/api/queue").status_code == 401
    assert api.post("/api/login", json={"user_id": "uw-01", "password": "nope"}).status_code == 401
    me = api.get("/api/me", headers=api.login("compliance-01")).json()
    assert me["role"] == "compliance" and not me["can_decide"] and not me["can_view_originals"]
    q = api.get("/api/queue", headers=api.login("uw-01")).json()
    assert len(q["open"]) == 50 and q["not_started"] == 50


def test_run_review_and_approve(api):
    h = api.login("uw-01")
    assert api.post("/api/applications/LN-2026-0018/run", headers=h).status_code == 202
    b = wait(api, h, "LN-2026-0018")
    assert b["copilot"]["status"] == "awaiting_underwriter" and b["decision_open"]
    assert [s["status"] for s in b["steps"]] == ["done"] * 5 + ["current"]
    assert b["risk"]["status"] == "ok" and b["memo"]["sections"] and len(b["files"]) == 17
    assert all(f["clause_no"] for f in b["findings"] if f["kind"] == "policy_check")
    for ch in b["chunks"]:   # every quoted sentence is inside the saved clause passage
        f = next(f for f in b["findings"] if f["clause_no"] == ch["clause_no"])
        assert " ".join(f["policy_text"].split()) in " ".join(ch["chunk_text"].split())
    trace = api.get("/api/applications/LN-2026-0018/trace", headers=h).json()
    assert trace[1]["node"] == "intake" and trace[1]["tables"][0]["rows"] and trace[-1]["pending"]
    doc = b["files"][0]["doc_id"]
    assert api.get(f"/api/applications/LN-2026-0018/files/{doc}/original", headers=h).status_code == 200
    assert api.get(f"/api/applications/LN-2026-0018/files/{doc}/original", headers=api.login("compliance-01")).status_code == 403
    assert "XXXX" in api.get(f"/api/applications/LN-2026-0018/files/{doc}/masked", headers=h).json()["text"]
    r = api.post("/api/applications/LN-2026-0018/decision", headers=api.login("analyst-01"),
                 json={"outcome": "approved", "rationale": "x"})
    assert r.status_code == 403
    r = api.post("/api/applications/LN-2026-0018/decision", headers=h, json={"outcome": "approved", "rationale": "Clean file."})
    assert r.status_code == 201 and r.json()["los_status"] == "sent" and r.json()["approval_token_hint"].startswith("APR-")
    assert any(e["actor_type"] == "human" for e in api.get("/api/applications/LN-2026-0018/audit", headers=h).json())


def test_gate_blocks_unsupported_rejection(api):
    h = api.login("uw-01")
    api.post("/api/applications/LN-2026-0045/run", headers=h)
    b = wait(api, h, "LN-2026-0045")
    assert [r["code"] for r in b["reason_codes"] if r["applies"]] == ["R-AMT-01"]
    r = api.post("/api/applications/LN-2026-0045/decision", headers=h,
                 json={"outcome": "rejected", "rationale": "x", "reason_codes": ["R-GST-01"]})
    assert r.status_code == 422 and "human gate" in r.json()["detail"]
    r = api.post("/api/applications/LN-2026-0045/decision", headers=h,
                 json={"outcome": "rejected", "rationale": "Above cap.", "reason_codes": ["R-AMT-01"]})
    assert r.status_code == 201 and r.json()["reasons"][0]["clause_no"] == "14.1"


def test_missing_documents_then_demo_reupload(api):
    h = api.login("analyst-01")
    api.post("/api/applications/LN-2026-0024/run", headers=h)
    b = wait(api, h, "LN-2026-0024")
    assert b["copilot"]["can_upload"] and b["copilot"]["demo_upload_available"] and b["request"]
    assert b["risk"] is None   # never scored
    assert api.post("/api/applications/LN-2026-0024/documents/demo", headers=h).status_code == 202
    b = wait(api, h, "LN-2026-0024")
    assert b["copilot"]["status"] == "awaiting_underwriter" and b["copilot"]["round"] == 2


def test_upload_and_score_retry(api, services):
    h = api.login("uw-01")
    fault(services, "scorecard", {"mode": "error", "status_code": 503})
    api.post("/api/applications/LN-2026-0030/run", headers=h)
    b = wait(api, h, "LN-2026-0030")
    assert b["risk"]["status"] == "error" and b["copilot"]["can_retry_score"]
    fault(services, "scorecard", None)
    assert api.post("/api/applications/LN-2026-0030/retry-score", headers=h).status_code == 202
    b = wait(api, h, "LN-2026-0030")
    assert b["risk"]["status"] == "ok"
    alerts = api.get("/api/quality", headers=h).json()["alerts"]
    assert all(a["service"] != "risk_scorecard" for a in alerts)
