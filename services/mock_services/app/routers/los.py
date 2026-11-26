"""Mock Loan Origination System (LOS).

The copilot reads applications from here and, only after an underwriter has approved, writes the
decision back. The decision endpoint needs an approval token and an Idempotency-Key header, the
same two controls the real Action agent will carry.
"""
import hashlib
import json
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator, model_validator

from .. import db
from ..security import fault_dependency, require_api_key

router = APIRouter(
    prefix="/los",
    tags=["Loan Origination System"],
    dependencies=[Depends(require_api_key), Depends(fault_dependency("los"))],
)

STAGES = ("intake", "documents_missing", "document_check", "policy_check", "risk_scoring",
          "memo_drafting", "memo_ready", "awaiting_decision", "decided")


class ApplicationIn(BaseModel):
    customer_id: str
    business_name: str
    product: str = "working_capital_loan"
    tenor_months: int = Field(12, gt=0)
    requested_amount: int = Field(gt=0, le=5_000_000, description="Rupees, up to Rs 50 lakh")


class StageIn(BaseModel):
    stage: Literal[STAGES]  # type: ignore[valid-type]


class DecisionIn(BaseModel):
    outcome: Literal["approved", "rejected", "sent_back"]
    rationale: str
    conditions: str | None = None
    approved_amount: int | None = Field(default=None, gt=0)
    reason_codes: list[str] = []
    decided_by: str
    approval_token: str = Field(description="Issued by the human gate. Mock rule: must start with 'APR-'")

    @field_validator("rationale", "decided_by")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        return v

    @model_validator(mode="after")
    def rejection_needs_reasons(self):
        if self.outcome == "rejected" and not self.reason_codes:
            raise ValueError("a rejection needs at least one reason code")
        return self


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _app_row(c, app_id: str):
    row = c.execute("SELECT * FROM applications WHERE app_id = ?", (app_id,)).fetchone()
    if row is None:
        raise HTTPException(404, f"Application {app_id} not found")
    return row


@router.get("/applications")
def list_applications(stage: str | None = None, limit: int = Query(50, ge=1, le=200)):
    with db.tx() as c:
        if stage:
            rows = c.execute("SELECT * FROM applications WHERE stage = ? ORDER BY submitted_at LIMIT ?", (stage, limit))
        else:
            rows = c.execute("SELECT * FROM applications ORDER BY submitted_at LIMIT ?", (limit,))
        return [dict(r) for r in rows.fetchall()]


@router.get("/applications/{app_id}")
def get_application(app_id: str):
    with db.tx() as c:
        return dict(_app_row(c, app_id))


@router.post("/applications", status_code=201)
def create_application(body: ApplicationIn):
    with db.tx() as c:
        if c.execute("SELECT 1 FROM customers WHERE customer_id = ?", (body.customer_id,)).fetchone() is None:
            raise HTTPException(422, f"Unknown customer_id {body.customer_id}")
        n = c.execute("SELECT COALESCE(MAX(CAST(SUBSTR(app_id, 9) AS INTEGER)), 0) + 1 FROM applications").fetchone()[0]
        app_id = f"LN-2026-{n:04d}"
        c.execute(
            "INSERT INTO applications (app_id, customer_id, business_name, product, tenor_months, requested_amount, "
            "stage, status, submitted_at) VALUES (?, ?, ?, ?, ?, ?, 'intake', 'open', ?)",
            (app_id, body.customer_id, body.business_name, body.product, body.tenor_months,
             body.requested_amount, _now()),
        )
        return dict(_app_row(c, app_id))


@router.patch("/applications/{app_id}/stage")
def update_stage(app_id: str, body: StageIn):
    with db.tx() as c:
        app = _app_row(c, app_id)
        if app["stage"] == "decided":
            raise HTTPException(409, "Application already decided")
        if body.stage == "decided":
            raise HTTPException(422, "Use POST /decision to decide an application")
        c.execute("UPDATE applications SET stage = ? WHERE app_id = ?", (body.stage, app_id))
        return dict(_app_row(c, app_id))


@router.get("/applications/{app_id}/decision")
def get_decision(app_id: str):
    with db.tx() as c:
        _app_row(c, app_id)
        row = c.execute("SELECT * FROM decisions WHERE app_id = ?", (app_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "No decision recorded")
        out = dict(row)
        out["reason_codes"] = json.loads(out["reason_codes"])
        return out


@router.post("/applications/{app_id}/decision", status_code=201)
def post_decision(app_id: str, body: DecisionIn,
                  idempotency_key: str = Header(alias="Idempotency-Key")):
    """Record the underwriter's decision. Replaying the same key with the same body returns the stored response."""
    request_hash = hashlib.sha256((app_id + body.model_dump_json()).encode()).hexdigest()
    with db.tx() as c:
        prior = c.execute("SELECT * FROM idempotency WHERE key = ?", (idempotency_key,)).fetchone()
        if prior is not None:
            if prior["request_hash"] != request_hash:
                raise HTTPException(422, "Idempotency-Key was already used with a different request")
            return JSONResponse(json.loads(prior["response_json"]), status_code=200,
                                headers={"Idempotent-Replay": "true"})

        app = _app_row(c, app_id)
        if c.execute("SELECT 1 FROM decisions WHERE app_id = ?", (app_id,)).fetchone():
            raise HTTPException(409, "A decision is already recorded for this application")
        if not body.approval_token.startswith("APR-") or len(body.approval_token) < 12:
            raise HTTPException(403, "Invalid approval token. Decisions are accepted only after the human gate")
        amount = body.approved_amount
        if body.outcome == "approved":
            amount = amount or app["requested_amount"]
            if amount > app["requested_amount"]:
                raise HTTPException(422, "approved_amount cannot exceed the requested amount")
        else:
            amount = None

        decided_at = _now()
        c.execute(
            "INSERT INTO decisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (app_id, body.outcome, body.rationale, body.conditions, amount,
             json.dumps(body.reason_codes), body.decided_by, body.approval_token, decided_at),
        )
        if body.outcome == "sent_back":
            c.execute("UPDATE applications SET stage = 'intake', status = 'sent_back' WHERE app_id = ?", (app_id,))
        else:
            c.execute("UPDATE applications SET stage = 'decided', status = ? WHERE app_id = ?",
                      (body.outcome, app_id))
        response = {
            "app_id": app_id, "outcome": body.outcome, "approved_amount": amount,
            "reason_codes": body.reason_codes, "decided_by": body.decided_by, "decided_at": decided_at,
        }
        c.execute("INSERT INTO idempotency VALUES (?, ?, ?)", (idempotency_key, request_hash, json.dumps(response)))
        return response
