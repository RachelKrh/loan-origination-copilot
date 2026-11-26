"""Numbers for the Quality and trust screen."""
from fastapi import APIRouter, Depends

from .. import auth, db

router = APIRouter(prefix="/api", tags=["Screens"])


@router.get("/quality")
def quality(user: dict = Depends(auth.current_user)):
    with db.read() as c:
        today = db.one_row(c, "SELECT * FROM v_quality_today") or {}
        accuracy = {r["kind"]: r["accuracy_pct"] for r in db.all_rows(c, "SELECT kind, accuracy_pct FROM v_eval_accuracy")}
        alerts = db.all_rows(
            c, "SELECT h.service, h.status, h.p95_ms, h.message, h.at FROM dependency_health h "
               "WHERE h.health_id = (SELECT MAX(health_id) FROM dependency_health WHERE service = h.service) "
               "AND h.status <> 'ok' ORDER BY h.at DESC")
    return {
        "median_memo_seconds": today.get("median_memo_seconds"),
        "p95_memo_seconds": today.get("p95_memo_seconds"),
        "applications_today": today.get("applications_today", 0),
        "sent_back_for_documents": today.get("sent_back_for_documents", 0),
        "guardrail_blocks_today": today.get("guardrail_blocks_today", 0),
        "pii_found_in_logs": today.get("pii_found_in_logs", 0),
        "avg_cost_inr": today.get("avg_cost_inr"),
        "completeness_accuracy_pct": accuracy.get("completeness"),
        "citation_accuracy_pct": accuracy.get("citation"),
        "alerts": alerts,
    }
