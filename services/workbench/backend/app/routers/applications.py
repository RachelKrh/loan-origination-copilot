"""Read endpoints for the screens (all need a signed-in user)."""
import mimetypes

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from loan_agents import service
from loan_agents.audit import logger as audit
from loan_agents.documents import store

from .. import auth, config, db, trace_view, views

router = APIRouter(prefix="/api", tags=["Screens"])
_viewed: set[tuple[str, str, str]] = set()


class LoginIn(BaseModel):
    user_id: str
    password: str


@router.get("/health")
def health():
    with db.read() as c:
        n = c.execute("SELECT COUNT(*) FROM application").fetchone()[0]
    return {"status": "ok", "database": str(config.DB_PATH), "applications": n}


@router.post("/login")
def login(body: LoginIn):
    user = auth.login(body.user_id.strip(), body.password)
    if not user:
        audit.event("workbench", body.user_id[:40], "login_failed", status="blocked", detail="authentication failed")
        raise HTTPException(401, "User id or password is wrong")
    return {"token": auth.issue(user["user_id"]), "user": user}


@router.post("/logout")
def logout(user: dict = Depends(auth.current_user)):
    return {"status": "ok"}


@router.get("/me")
def me(user: dict = Depends(auth.current_user)):
    return user


@router.get("/reason-codes")
def reason_codes(user: dict = Depends(auth.current_user)):
    with db.read() as c:
        return db.all_rows(c, "SELECT reason_code AS code, label, clause_no, policy_version FROM reason_code WHERE active = 1 ORDER BY rowid")


@router.get("/queue")
def queue(user: dict = Depends(auth.current_user)):
    with db.read() as c:
        open_rows = db.all_rows(
            c, "SELECT q.*, d.outcome AS decision_outcome, r.status AS copilot_status, r.note AS copilot_note "
               "FROM v_work_queue q LEFT JOIN decision d ON d.app_id = q.app_id "
               "LEFT JOIN copilot_run r ON r.app_id = q.app_id ORDER BY q.sla_due_at")
        decided = db.all_rows(
            c, "SELECT a.app_id, a.business_name, a.requested_amount, d.outcome, d.decided_at, d.los_status FROM application a "
               "JOIN decision d ON d.app_id = a.app_id WHERE a.stage = 'decided' AND d.outcome <> 'sent_back' "
               "ORDER BY d.decided_at DESC")
        counts = {r["status"]: r["n"] for r in db.all_rows(c, "SELECT status, COUNT(*) AS n FROM copilot_run GROUP BY status")}
    for r in open_rows:
        r["copilot_status"] = "running" if r["copilot_status"] == "queued" else (r["copilot_status"] or "not_started")
        r["copilot_note"] = r["copilot_note"] or "Not yet processed"
        r["stage_label"] = ("Not started" if r["copilot_status"] == "not_started" else
                            "Sent back to intake" if r["decision_outcome"] == "sent_back" else
                            views.STAGE_LABELS.get(r["stage"], r["stage"]))
        r["flags"] = views.queue_flags(r)
    for r in decided:
        r["outcome_label"] = views.OUTCOME_LABELS[r["outcome"]]
    return {"open": open_rows, "decided": decided, "running": counts.get("running", 0) + counts.get("queued", 0),
            "not_started": counts.get("not_started", 0)}


@router.get("/applications/{app_id}")
def application(app_id: str, user: dict = Depends(auth.current_user)):
    return views.case_bundle(app_id)


@router.get("/applications/{app_id}/audit")
def audit_trail(app_id: str, user: dict = Depends(auth.current_user)):
    with db.read() as c:
        if not db.one_row(c, "SELECT 1 AS x FROM application WHERE app_id = ?", (app_id,)):
            raise HTTPException(404, f"Application {app_id} not found")
        rows = db.all_rows(c, "SELECT * FROM audit_event WHERE app_id = ? ORDER BY event_at, event_id", (app_id,))
    out = []
    for r in rows:
        versions = [r[k] for k in ("prompt_version", "ruleset_version", "policy_index_version", "scorecard_version",
                                   "graph_version", "model_name") if r[k]]
        out.append({"event_id": r["event_id"], "event_at": r["event_at"], "actor_type": r["actor_type"], "actor_name": r["actor_name"],
                    "action": r["action"], "versions": " · ".join(versions), "pii_tokens_masked": r["pii_tokens_masked"],
                    "injection_scan": r["injection_scan"]})
    return out


@router.get("/applications/{app_id}/trace")
def trace(app_id: str, user: dict = Depends(auth.current_user)):
    return trace_view.trace(app_id)


def _doc(app_id: str, doc_id: str):
    v = service.view(app_id)
    for d in (v.values.get("documents", []) if v.exists else []):
        if d.doc_id == doc_id:
            return d
    raise HTTPException(404, "Document not found")


@router.get("/applications/{app_id}/files/{doc_id}/masked")
def masked(app_id: str, doc_id: str, user: dict = Depends(auth.current_user)):
    d = _doc(app_id, doc_id)
    return {"filename": d.filename, "text": d.text, "tables": d.tables[:6], "injection_matches": d.injection_matches}


@router.get("/applications/{app_id}/files/{doc_id}/original")
def original(app_id: str, doc_id: str, user: dict = Depends(auth.require(auth.CAN_OPERATE, "view original documents (they contain personal data)"))):
    d = _doc(app_id, doc_id)
    path = store.original_path(d)
    if path is None:
        raise HTTPException(404, "Original file not available")
    key = (user["user_id"], app_id, doc_id)
    if key not in _viewed:
        _viewed.add(key)
        audit.event(app_id, user["user_id"], "document_viewed", detail=f"original {d.filename} ({d.doc_id}) viewed")
    return Response(path.read_bytes(), media_type=mimetypes.guess_type(d.filename)[0] or d.mime,
                    headers={"Content-Disposition": f'inline; filename="{d.filename}"', "Cache-Control": "no-store"})
