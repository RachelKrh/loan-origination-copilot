"""Mock of the bank's existing ML risk scorecard.

The copilot calls this through its adapter layer and shows the result to the underwriter.
The LLM never creates, edits or overrides the score. Scoring rules live in app/scorecard_rules.json
(see app/scorecard_engine.py). The service is stateless: it reads no database and no vector store,
and scores only the values sent in the request. Extracted document data arrives as the request body.
"""
import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .. import scorecard_engine as engine
from ..security import fault_dependency, require_api_key

router = APIRouter(
    prefix="/scorecard",
    tags=["Risk scorecard"],
    dependencies=[Depends(require_api_key), Depends(fault_dependency("scorecard"))],
)


# Values for the sample request shown in /docs (application 0412). Inputs not listed here get a mid-range value.
SAMPLE = {"bureau_score": 712, "business_vintage_years": 6, "cheque_returns_12m": 3, "turnover_variance_pct": 13.8,
          "avg_balance_12m": 620000, "requested_amount": 3200000, "annual_bank_credits": 33100000,
          "max_gst_filing_delay_days": 41}


def _example_features() -> dict[str, Any]:
    """One value for every input currently defined in scorecard_rules.json."""
    out: dict[str, Any] = {}
    for name, spec in engine.current()["inputs"].items():
        if name in SAMPLE:
            out[name] = SAMPLE[name]
            continue
        lo, hi = spec.get("min"), spec.get("max")
        v = (lo + hi) / 2 if lo is not None and hi is not None else (lo if lo is not None else hi if hi is not None else 0)
        out[name] = int(v) if spec["type"] == "int" else float(v)
    return out


def _add_example(schema: dict, model: type) -> None:
    schema["examples"] = [{"app_id": "LN-2026-0412", "customer_id": "CUST-0412", "features": _example_features()}]


class ScoreIn(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_add_example)
    app_id: str
    customer_id: str          # tokenised id, never PAN
    features: dict[str, Any] = Field(
        description="One number per input defined in scorecard_rules.json. GET /scorecard/model lists them with their allowed ranges.")


@router.post("/score")
def score(body: ScoreIn):
    cfg = engine.current()
    clean, errors = engine.validate_features(cfg, body.features)
    if errors:
        raise HTTPException(422, detail=errors)
    result = engine.score(cfg, clean)
    return {
        "app_id": body.app_id,
        "customer_id": body.customer_id,
        **result,
        "scorecard_version": cfg["version"],
        "input_hash": hashlib.sha256(json.dumps(clean, sort_keys=True).encode()).hexdigest(),
        "scored_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


@router.get("/model")
def model_card():
    cfg = engine.current()
    return {
        "scorecard_version": cfg["version"],
        "score_range": [cfg["score_min"], cfg["score_max"]],
        "base_score": cfg["base_score"],
        "bands": [{"name": b["name"], "min_score": b["min_score"]} for b in cfg["bands"]],
        "inputs": cfg["inputs"],
        "rules": [
            {"key": r["key"], "label": r.get("label", r["key"]), "feature": r["feature"],
             "pivot": r["pivot"], "slope": r["slope"],
             "reason_code": r["reason_code"], "reason_text": r["reason_text"]}
            for r in cfg["rules"]
        ],
        "forbidden_fields": cfg["forbidden_fields"],
        "rules_file": engine.current_path(),
    }
