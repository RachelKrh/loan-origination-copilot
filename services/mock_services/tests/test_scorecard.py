import copy
import json

import pytest
from fastapi.testclient import TestClient

from app import scorecard_engine as engine
from app.main import app

H = {"X-API-Key": "dev-key"}

CASE_0412 = {"bureau_score": 712, "business_vintage_years": 6, "cheque_returns_12m": 3, "turnover_variance_pct": 13.8,
             "avg_balance_12m": 620000, "requested_amount": 3200000, "annual_bank_credits": 33100000,
             "max_gst_filing_delay_days": 41}
STRONG = {"bureau_score": 765, "business_vintage_years": 10, "cheque_returns_12m": 0, "turnover_variance_pct": 2,
          "avg_balance_12m": 1260000, "requested_amount": 4500000, "annual_bank_credits": 95000000,
          "max_gst_filing_delay_days": 0}
WEAK = {"bureau_score": 600, "business_vintage_years": 1, "cheque_returns_12m": 6, "turnover_variance_pct": 30,
        "avg_balance_12m": 50000, "requested_amount": 4000000, "annual_bank_credits": 12000000,
        "max_gst_filing_delay_days": 90}
WORST = {"bureau_score": 300, "business_vintage_years": 0, "cheque_returns_12m": 50, "turnover_variance_pct": 100,
         "avg_balance_12m": -1000, "requested_amount": 5000000, "annual_bank_credits": 1000000,
         "max_gst_filing_delay_days": 365}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.delenv("SCORECARD_RULES_PATH", raising=False)
    with TestClient(app) as c:
        engine.load(engine.DEFAULT_PATH)
        app.openapi_schema = None
        yield c
    monkeypatch.delenv("SCORECARD_RULES_PATH", raising=False)
    engine.load(engine.DEFAULT_PATH)
    app.openapi_schema = None


def post(client, features, app_id="LN-2026-0412", **kw):
    return client.post("/scorecard/score", headers=H,
                       json={"app_id": app_id, "customer_id": "CUST-0412", "features": features}, **kw)


# ---------------------------------------------------------------- scoring
def test_case_0412_matches_prototype(client):
    r = post(client, CASE_0412)
    assert r.status_code == 200
    j = r.json()
    assert j["score"] == 648 and j["band"] == "Medium" and j["scorecard_version"] == "Scorecard v3.2"
    assert [x["code"] for x in j["reason_codes"]] == ["RC-CHEQUE-RETURNS", "RC-TURNOVER-MISMATCH", "RC-GST-DELAY"]
    assert j["contributions"]["cheque_returns"] == -60 and j["contributions"]["turnover_mismatch"] == -26.4


def test_strong_and_weak_applicants(client):
    strong = post(client, STRONG).json()
    assert strong["score"] == 806 and strong["band"] == "Low" and strong["reason_codes"] == []
    weak = post(client, WEAK).json()
    assert weak["score"] == 379 and weak["band"] == "High"
    assert [x["code"] for x in weak["reason_codes"]] == ["RC-CHEQUE-RETURNS", "RC-TURNOVER-MISMATCH", "RC-BUREAU-SCORE"]


def test_score_is_clamped_to_range(client):
    j = post(client, WORST).json()
    assert j["score"] == 300 and j["band"] == "High"


def test_deterministic_and_input_hash(client):
    a, b = post(client, CASE_0412).json(), post(client, CASE_0412).json()
    assert a["score"] == b["score"] and a["input_hash"] == b["input_hash"]
    other = post(client, {**CASE_0412, "cheque_returns_12m": 0}).json()
    assert other["input_hash"] != a["input_hash"] and other["score"] > a["score"]


def test_accepts_whole_number_floats(client):
    assert post(client, {**CASE_0412, "bureau_score": 712.0}).status_code == 200


# ---------------------------------------------------------------- validation
def errors_of(r):
    return {e["field"]: e["error"] for e in r.json()["detail"]}


def test_missing_and_unknown_fields(client):
    feats = {k: v for k, v in CASE_0412.items() if k != "bureau_score"}
    feats["favourite_colour"] = "blue"
    r = post(client, feats)
    assert r.status_code == 422
    e = errors_of(r)
    assert e["bureau_score"] == "missing" and e["favourite_colour"] == "unknown field"


def test_protected_and_proxy_fields_rejected(client):
    r = post(client, {**CASE_0412, "gender": "F", "PIN_CODE": 560001})
    assert r.status_code == 422
    e = errors_of(r)
    assert "protected attribute" in e["gender"] and "protected attribute" in e["PIN_CODE"]


def test_top_level_extra_field_rejected(client):
    r = client.post("/scorecard/score", headers=H, json={
        "app_id": "x", "customer_id": "y", "features": CASE_0412, "religion": "x"})
    assert r.status_code == 422


def test_range_and_type_errors(client):
    r = post(client, {**CASE_0412, "bureau_score": 950, "cheque_returns_12m": 1.5,
                      "business_vintage_years": "six", "requested_amount": 0, "max_gst_filing_delay_days": True})
    e = errors_of(r)
    assert "at most" in e["bureau_score"] and "whole number" in e["cheque_returns_12m"]
    assert e["business_vintage_years"] == "must be a number" and "at least" in e["requested_amount"]
    assert e["max_gst_filing_delay_days"] == "must be a number"


def test_features_must_be_object(client):
    r = client.post("/scorecard/score", headers=H, json={"app_id": "x", "customer_id": "y", "features": [1, 2]})
    assert r.status_code == 422


# ---------------------------------------------------------------- access, faults, model card
def test_requires_api_key(client):
    r = client.post("/scorecard/score", json={"app_id": "x", "customer_id": "y", "features": CASE_0412})
    assert r.status_code == 401
    assert client.get("/scorecard/model").status_code == 401


def test_fault_injection(client):
    r = client.post("/scorecard/score", headers={**H, "X-Mock-Fault": "error:503"},
                    json={"app_id": "x", "customer_id": "y", "features": CASE_0412})
    assert r.status_code == 503
    client.put("/admin/faults/scorecard", headers=H, json={"mode": "error", "status_code": 500, "remaining": 1})
    assert post(client, CASE_0412).status_code == 500
    assert post(client, CASE_0412).status_code == 200


def test_docs_sample_body_has_every_input(client):
    schema = client.get("/openapi.json").json()["components"]["schemas"]["ScoreIn"]
    example = schema["examples"][0]
    assert set(example) == {"app_id", "customer_id", "features"}
    assert example["features"] == CASE_0412
    # and the sample is itself a valid request that scores 648
    r = client.post("/scorecard/score", headers=H, json=example)
    assert r.status_code == 200 and r.json()["score"] == 648


def test_docs_sample_follows_the_rules_file(client, tmp_path, monkeypatch):
    def tweak(cfg):
        cfg["inputs"]["years_with_bank_branch"] = {"type": "int", "min": 0, "max": 20, "description": "extra input"}
    monkeypatch.setenv("SCORECARD_RULES_PATH", str(write_rules(tmp_path, tweak)))
    assert client.post("/admin/scorecard/reload", headers=H).status_code == 200
    features = client.get("/openapi.json").json()["components"]["schemas"]["ScoreIn"]["examples"][0]["features"]
    assert features["years_with_bank_branch"] == 10 and len(features) == 9


def test_model_card(client):
    j = client.get("/scorecard/model", headers=H).json()
    assert j["scorecard_version"] == "Scorecard v3.2" and j["score_range"] == [300, 900]
    assert [b["name"] for b in j["bands"]] == ["Low", "Medium", "High"]
    assert len(j["rules"]) == 7 and "gender" in j["forbidden_fields"] and "bureau_score" in j["inputs"]


# ---------------------------------------------------------------- configurable rules
def write_rules(tmp_path, mutate):
    cfg = json.loads(engine.DEFAULT_PATH.read_text(encoding="utf-8"))
    mutate(cfg)
    p = tmp_path / "rules.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


def test_rules_file_drives_the_score(client, tmp_path, monkeypatch):
    def tweak(cfg):
        cfg["version"] = "Scorecard v9.9"
        cfg["base_score"] = 800
        for r in cfg["rules"]:
            if r["key"] == "cheque_returns":
                r["slope"] = -10
    monkeypatch.setenv("SCORECARD_RULES_PATH", str(write_rules(tmp_path, tweak)))
    r = client.post("/admin/scorecard/reload", headers=H)
    assert r.status_code == 200 and r.json()["scorecard_version"] == "Scorecard v9.9"
    j = post(client, CASE_0412).json()
    # base +89 over the default, cheque returns now -30 instead of -60
    assert j["score"] == 648 + 89 + 30 and j["scorecard_version"] == "Scorecard v9.9"


def test_bands_come_from_the_file(client, tmp_path, monkeypatch):
    def tweak(cfg):
        cfg["bands"] = [{"name": "Low", "min_score": 900}, {"name": "Medium", "min_score": 650}, {"name": "High", "min_score": 0}]
    monkeypatch.setenv("SCORECARD_RULES_PATH", str(write_rules(tmp_path, tweak)))
    client.post("/admin/scorecard/reload", headers=H)
    assert post(client, CASE_0412).json()["band"] == "High"   # 648 is now below 650


def test_changing_an_input_range_in_the_file(client, tmp_path, monkeypatch):
    def tweak(cfg):
        cfg["inputs"]["bureau_score"]["max"] = 700
    monkeypatch.setenv("SCORECARD_RULES_PATH", str(write_rules(tmp_path, tweak)))
    client.post("/admin/scorecard/reload", headers=H)
    assert post(client, CASE_0412).status_code == 422


def test_bad_rules_file_is_rejected_and_old_rules_stay(client, tmp_path, monkeypatch):
    def tweak(cfg):
        cfg["rules"][0]["feature"] = "no_such_feature"
        cfg["rules"][1]["slope"] = "steep"
    monkeypatch.setenv("SCORECARD_RULES_PATH", str(write_rules(tmp_path, tweak)))
    r = client.post("/admin/scorecard/reload", headers=H)
    assert r.status_code == 422 and "no_such_feature" in r.json()["detail"] and "slope" in r.json()["detail"]
    assert post(client, CASE_0412).json()["score"] == 648


def test_load_errors(tmp_path):
    with pytest.raises(engine.ConfigError, match="not found"):
        engine.load(tmp_path / "nope.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(engine.ConfigError, match="not valid JSON"):
        engine.load(bad)
    cfg = json.loads(engine.DEFAULT_PATH.read_text(encoding="utf-8"))
    cfg["bands"] = [{"name": "Only", "min_score": 500}]
    bad.write_text(json.dumps(cfg), encoding="utf-8")
    with pytest.raises(engine.ConfigError, match="lowest band"):
        engine.load(bad)
    cfg2 = copy.deepcopy(json.loads(engine.DEFAULT_PATH.read_text(encoding="utf-8")))
    cfg2["rules"].append(cfg2["rules"][0])
    bad.write_text(json.dumps(cfg2), encoding="utf-8")
    with pytest.raises(engine.ConfigError, match="duplicate key"):
        engine.load(bad)
    engine.load(engine.DEFAULT_PATH)
