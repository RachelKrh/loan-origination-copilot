"""Test controls: reset the data and inject failures so the demo can show one being handled."""
from dataclasses import asdict
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .. import db, scorecard_engine, security

router = APIRouter(prefix="/admin", tags=["Test controls"], dependencies=[Depends(security.require_api_key)])


class FaultIn(BaseModel):
    mode: Literal["none", "latency", "error", "timeout"]
    delay_ms: int = Field(0, ge=0, le=60000)
    status_code: int = Field(503, ge=400, le=599)
    remaining: int | None = Field(default=None, ge=1, description="Apply to the next N requests, then clear. Omit for until cleared")


@router.post("/reset")
def reset():
    """Rebuild the database from seed.json and clear all faults."""
    db.reset()
    security.clear_faults()
    return {"status": "reset"}


@router.post("/scorecard/reload")
def reload_scorecard(request: Request):
    """Re-read scorecard_rules.json (or SCORECARD_RULES_PATH). A bad file is rejected and the old rules stay active."""
    try:
        cfg = scorecard_engine.load()
    except scorecard_engine.ConfigError as ex:
        raise HTTPException(422, f"Rules not reloaded, previous rules still active: {ex}")
    request.app.openapi_schema = None   # rebuild /docs so the sample request matches the new inputs
    return {"scorecard_version": cfg["version"], "rules": len(cfg["rules"]), "rules_file": scorecard_engine.current_path()}


@router.get("/faults")
def list_faults():
    return {s: asdict(f) for s, f in security.get_faults().items()}


@router.put("/faults/{service}")
def set_fault(service: str, body: FaultIn):
    if service not in security.SERVICES:
        raise HTTPException(404, f"service must be one of {', '.join(security.SERVICES)}")
    security.set_fault(service, security.Fault(body.mode, body.delay_ms, body.status_code, body.remaining))
    return {service: asdict(security.get_faults()[service])}


@router.delete("/faults")
def clear_faults():
    security.clear_faults()
    return {"status": "cleared"}
