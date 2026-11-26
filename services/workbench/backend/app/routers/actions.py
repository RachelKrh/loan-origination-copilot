"""Write endpoints: running the copilot, applicant documents, the underwriter's decision (through the
LangGraph human gate), LOS retry, score retry, memo edits and the draft request to the applicant.

The decision is NOT written to the LOS here. It resumes the workflow's human-gate interrupt; the gate
validates it in code (role, clauses, cap, overrides) and issues the approval token, and only then does the
Action agent write to the LOS. A blocked decision returns 422 with the gate's reason.
"""
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field, field_validator

from loan_agents import service
from loan_agents.documents import store

from .. import auth, config, db, engine, views

router = APIRouter(prefix="/api", tags=["Actions"])
operate = auth.require(auth.CAN_OPERATE, "run the copilot or upload documents")
decide_role = auth.require(auth.CAN_DECIDE, "approve, reject or send back (underwriters only)")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _not_blank(v: str) -> str:
    if not v.strip():
        raise ValueError("must not be blank")
    return v


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Literal["approved", "rejected", "sent_back"]
    rationale: str = Field(max_length=4000)
    conditions: str | None = Field(default=None, max_length=2000)
    approved_amount: int | None = Field(default=None, gt=0)
    reason_codes: list[str] = Field(default_factory=list, max_length=20)

    _rationale = field_validator("rationale")(_not_blank)


class MemoEditIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    edited_text: str = Field(max_length=20000)

    _text = field_validator("edited_text")(_not_blank)


class RequestEditIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str | None = Field(default=None, max_length=300)
    body: str | None = Field(default=None, max_length=10000)


def _get_app(c, app_id: str) -> dict:
    app = db.one_row(c, "SELECT * FROM application WHERE app_id = ?", (app_id,))
    if not app:
        raise HTTPException(404, f"Application {app_id} not found")
    return app


def _run_status(app_id: str) -> str:
    with db.read() as c:
        _get_app(c, app_id)
        r = db.one_row(c, "SELECT status FROM copilot_run WHERE app_id = ?", (app_id,))
    return r["status"] if r else "not_started"


# ---------------------------------------------------------------- running the copilot
@router.post("/applications/{app_id}/run", status_code=202)
def run(app_id: str, user: dict = Depends(operate)):
    if _run_status(app_id) != "not_started":
        raise HTTPException(409, "The copilot has already processed this application. Use the actions on the case.")
    engine.start(app_id)
    return {"status": "started"}


@router.post("/run-all", status_code=202)
def run_all(user: dict = Depends(operate)):
    with db.read() as c:
        refs = [r["app_id"] for r in db.all_rows(c, "SELECT app_id FROM copilot_run WHERE status = 'not_started' ORDER BY app_id")]
    for ref in refs:
        engine.start(ref)
    return {"started": len(refs)}


@router.post("/applications/{app_id}/documents", status_code=202)
async def upload(app_id: str, files: list[UploadFile] = File(...), user: dict = Depends(operate)):
    if _run_status(app_id) != "awaiting_applicant":
        raise HTTPException(409, "This application is not waiting for applicant documents.")
    rnd = service.view(app_id).values.get("round", 1) + 1
    data = [(f.filename or "upload", await f.read()) for f in files]
    saved, rejected = store.save_uploads(app_id, rnd, data)
    if not saved:
        raise HTTPException(422, "No acceptable file: " + "; ".join(rejected or ["nothing uploaded"]))
    engine.submit_documents(app_id, saved, user["user_id"])
    return {"status": "started", "accepted": [p.name for p in saved], "rejected": rejected}


@router.post("/applications/{app_id}/documents/demo", status_code=202)
def upload_demo(app_id: str, user: dict = Depends(operate)):
    if _run_status(app_id) != "awaiting_applicant":
        raise HTTPException(409, "This application is not waiting for applicant documents.")
    files = store.demo_upload_files(app_id)
    if not files:
        raise HTTPException(404, "No prepared re-upload for this application.")
    engine.submit_documents(app_id, files, user["user_id"])
    return {"status": "started", "accepted": [p.name for p in files], "rejected": []}


@router.post("/applications/{app_id}/retry-score", status_code=202)
def retry_score(app_id: str, user: dict = Depends(decide_role)):
    if _run_status(app_id) != "awaiting_underwriter":
        raise HTTPException(409, "The score can be retried only while the case waits for your decision.")
    engine.retry_score(app_id, user)
    return {"status": "started"}


# ---------------------------------------------------------------- decision (resumes the human gate)
DECISION = {"approved": "APPROVE", "rejected": "REJECT", "sent_back": "SEND_BACK"}


@router.post("/applications/{app_id}/decision", status_code=201)
def decide(app_id: str, body: DecisionIn, user: dict = Depends(decide_role)):
    with db.read() as c:
        app = _get_app(c, app_id)
        blocked = views.decision_block_reason(c, app)
    if blocked:
        raise HTTPException(409, blocked)
    decision = DECISION[body.outcome]
    conditions = [x.strip() for x in (body.conditions or "").split(";") if x.strip()]
    if decision == "APPROVE" and conditions:
        decision = "APPROVE_WITH_CONDITIONS"
    try:
        v = engine.decide(app_id, user, decision=decision, approved_amount=body.approved_amount, conditions=conditions,
                          justification=body.rationale.strip(), reason_codes=body.reason_codes)
    except service.AuthError as e:
        raise HTTPException(403, str(e)) from None
    except ValueError as e:
        raise HTTPException(409, str(e)) from None
    if v.status == "AWAITING_UNDERWRITER" and str(v.status_reason or "").startswith("decision blocked"):
        raise HTTPException(422, "Decision blocked by the human gate: " + v.status_reason.split(":", 1)[1].strip())
    with db.read() as c:
        d = views.decision_view(c, app_id)
    if d is None:
        raise HTTPException(500, f"The decision was not recorded ({v.status}: {v.status_reason})")
    return d


@router.post("/applications/{app_id}/decision/retry-los")
def retry_los(app_id: str, user: dict = Depends(decide_role)):
    if _run_status(app_id) != "awaiting_ops":
        raise HTTPException(409, "There is no failed LOS update to retry for this application.")
    engine.retry_write(app_id, user["user_id"])
    with db.read() as c:
        d = views.decision_view(c, app_id)
    if not d:
        raise HTTPException(404, "No decision recorded for this application")
    return d


# ---------------------------------------------------------------- memo edits
@router.post("/applications/{app_id}/memo/edit", status_code=201)
def edit_memo(app_id: str, body: MemoEditIn, user: dict = Depends(decide_role)):
    with db.write() as c:
        _get_app(c, app_id)
        memo = db.one_row(c, "SELECT memo_id FROM memo WHERE app_id = ? ORDER BY version DESC LIMIT 1", (app_id,))
        if not memo:
            raise HTTPException(404, "There is no memo to edit yet")
        if db.one_row(c, "SELECT 1 AS x FROM decision WHERE app_id = ? AND outcome <> 'sent_back'", (app_id,)):
            raise HTTPException(409, "The memo can no longer be edited after a decision")
        c.execute("INSERT INTO memo_revision (memo_id, edited_by, edited_text) VALUES (?, ?, ?)",
                  (memo["memo_id"], user["user_id"], body.edited_text.strip()))
        c.execute("UPDATE memo SET status = 'edited' WHERE memo_id = ?", (memo["memo_id"],))
        db.add_audit(c, app_id, "human", f"{user['name']} ({user['user_id']})", "Edited the credit memo draft")
    return {"status": "saved"}


# ---------------------------------------------------------------- draft request to the applicant
def _request_row(c, app_id: str) -> dict:
    r = db.one_row(c, "SELECT * FROM applicant_request WHERE app_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1", (app_id,))
    if not r:
        raise HTTPException(404, "There is no draft request for this application")
    if r["status"] not in ("draft", "edited"):
        raise HTTPException(409, "The request has already been handed over")
    return r


def _request_out(c, app_id: str) -> dict:
    return views._request_view(c, app_id)


@router.patch("/applications/{app_id}/request")
def edit_request(app_id: str, body: RequestEditIn, user: dict = Depends(operate)):
    if body.subject is None and body.body is None:
        raise HTTPException(422, "Nothing to change")
    if (body.subject is not None and not body.subject.strip()) or (body.body is not None and not body.body.strip()):
        raise HTTPException(422, "Subject and body must not be blank")
    with db.write() as c:
        _get_app(c, app_id)
        r = _request_row(c, app_id)
        c.execute("UPDATE applicant_request SET subject = ?, body = ?, status = 'edited' WHERE request_id = ?",
                  (body.subject if body.subject is not None else r["subject"], body.body if body.body is not None else r["body"], r["request_id"]))
        db.add_audit(c, app_id, "human", f"{user['name']} ({user['user_id']})", "Edited the draft request to the applicant")
        return _request_out(c, app_id)


@router.post("/applications/{app_id}/request/hand-off")
def hand_off_request(app_id: str, user: dict = Depends(operate)):
    with db.write() as c:
        _get_app(c, app_id)
        r = _request_row(c, app_id)
        c.execute("UPDATE applicant_request SET status = 'handed_to_rm', handed_to = ?, handed_at = ? WHERE request_id = ?",
                  (config.RM_USER_ID, _now(), r["request_id"]))
        db.add_audit(c, app_id, "human", f"{user['name']} ({user['user_id']})",
                     "Handed the draft request to the relationship manager for sending")
        return _request_out(c, app_id)
