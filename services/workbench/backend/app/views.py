"""Read-side shaping: turns copilot.db rows into the JSON the screens need."""
import json
from typing import Any

from fastapi import HTTPException

from . import db

STAGE_LABELS = {
    "intake": "Intake",
    "documents_missing": "Documents missing",
    "document_check": "Document check running",
    "policy_check": "Policy check running",
    "risk_scoring": "Risk scoring running",
    "memo_drafting": "Memo being drafted",
    "memo_ready": "Memo ready",
    "awaiting_decision": "Awaiting your decision",
    "decided": "Decided",
}
GAP_STATUSES = ("missing", "partly_readable", "partial")
SECTION_TITLES = [("summary", "1. Summary"), ("strengths", "2. Strengths"), ("risks", "3. Risks"),
                  ("deviations", "4. Policy deviations"), ("recommendation", "5. Recommendation")]
OUTCOME_LABELS = {"approved": "Approved", "rejected": "Rejected", "sent_back": "Sent back for more information"}
DECIDABLE_STAGES = ("memo_ready", "awaiting_decision")


def join_phrases(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def queue_flags(row: dict) -> str:
    parts = []
    if row["deviations"]:
        parts.append(f"{row['deviations']} deviation{'s' if row['deviations'] != 1 else ''}")
    if row["docs_with_gaps"]:
        n = row["docs_with_gaps"]
        parts.append(f"{n} document{'s' if n != 1 else ''} missing")
    return ", ".join(parts) or "None"


def decision_view(c, app_id: str) -> dict[str, Any] | None:
    d = db.one_row(c, "SELECT * FROM decision WHERE app_id = ?", (app_id,))
    if not d:
        return None
    reasons = db.all_rows(
        c, "SELECT r.reason_code AS code, r.label, r.clause_no, r.policy_version FROM decision_reason dr "
           "JOIN reason_code r ON r.reason_code = dr.reason_code WHERE dr.app_id = ? ORDER BY dr.rowid", (app_id,))
    token = d["approval_token"]
    return {
        "outcome": d["outcome"], "outcome_label": OUTCOME_LABELS[d["outcome"]], "rationale": d["rationale"],
        "conditions": d["conditions"], "approved_amount": d["approved_amount"], "decided_by": d["decided_by"],
        "decided_at": d["decided_at"], "reasons": reasons, "approval_token_hint": f"{token[:4]}…{token[-4:]}",
        "los_status": d["los_status"], "los_error": d["los_error"], "los_pushed_at": d["los_pushed_at"],
    }


def decision_block_reason(c, app: dict) -> str | None:
    """Why a decision cannot be recorded now, or None if it can."""
    if db.one_row(c, "SELECT 1 AS x FROM decision WHERE app_id = ?", (app["app_id"],)):
        return "A decision is already recorded for this application."
    has_memo = db.one_row(c, "SELECT 1 AS x FROM memo WHERE app_id = ?", (app["app_id"],))
    if app["stage"] not in DECIDABLE_STAGES or not has_memo:
        return "Decision unlocks when the copilot has a complete memo."
    return None


def _request_view(c, app_id: str) -> dict | None:
    r = db.one_row(c, "SELECT * FROM applicant_request WHERE app_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1", (app_id,))
    if r:
        r["missing_items"] = json.loads(r["missing_items"])
    return r


def _risk_view(c, app_id: str) -> dict | None:
    r = db.one_row(c, "SELECT * FROM risk_result WHERE app_id = ?", (app_id,))
    if not r:
        return None
    raw = json.loads(r["reason_codes"]) if r["reason_codes"] else []
    r["reason_codes"] = [x if isinstance(x, dict) else {"text": str(x)} for x in raw]
    return r


def _memo_view(c, app_id: str) -> dict | None:
    memo = db.one_row(c, "SELECT * FROM memo WHERE app_id = ? ORDER BY version DESC LIMIT 1", (app_id,))
    if not memo:
        return None
    claims = db.all_rows(
        c, "SELECT claim_id, section, claim_text, clause_no, policy_version, evidence_label, finding_id FROM memo_claim "
           "WHERE memo_id = ? ORDER BY position, rowid", (memo["memo_id"],))
    # the facts each sentence cites, with their values, so the UI can show what an F-number means
    cited: dict[str, list[dict]] = {}
    for r in db.all_rows(
            c, "SELECT cf.claim_id, cf.fact_id, f.name, f.value, f.source_label FROM memo_claim_fact cf "
               "JOIN memo_claim mc ON mc.claim_id = cf.claim_id "
               "LEFT JOIN memo_fact f ON f.memo_id = mc.memo_id AND f.fact_id = cf.fact_id "
               "WHERE mc.memo_id = ? ORDER BY cf.fact_id", (memo["memo_id"],)):
        cited.setdefault(r["claim_id"], []).append(
            {"fact_id": r["fact_id"], "name": r["name"], "value": r["value"], "source": r["source_label"]})
    sections = []
    for key, title in SECTION_TITLES:
        items = [
            {"text": x["claim_text"],
             "policy": {"clause_no": x["clause_no"], "policy_version": x["policy_version"],
                        "label": f"Policy §{x['clause_no']} {x['policy_version']}"} if x["clause_no"] else None,
             "evidence": x["evidence_label"],
             "facts": cited.get(x["claim_id"], [])}
            for x in claims if x["section"] == key
        ]
        if items:
            sections.append({"key": key, "title": title, "claims": items})
    revision = db.one_row(
        c, "SELECT edited_by, edited_text, edited_at FROM memo_revision WHERE memo_id = ? ORDER BY edited_at DESC, rowid DESC LIMIT 1",
        (memo["memo_id"],))
    return {
        "memo_id": memo["memo_id"], "status": memo["status"], "prompt_version": memo["prompt_version"],
        "model_name": memo["model_name"], "generation_seconds": memo["generation_seconds"],
        "ai_disclosure": bool(memo["ai_disclosure"]), "sections": sections, "revision": revision,
    }


COPILOT_NOTE = {"not_started": "The copilot has not processed this application yet."}


def copilot_view(c, app_id: str) -> dict[str, Any]:
    from loan_agents.documents import store
    r = db.one_row(c, "SELECT * FROM copilot_run WHERE app_id = ?", (app_id,)) or {"status": "not_started", "round": 1}
    status = "running" if r["status"] == "queued" else r["status"]
    risk = db.one_row(c, "SELECT status FROM risk_result WHERE app_id = ?", (app_id,))
    return {"status": status, "note": r.get("note") or COPILOT_NOTE.get(status), "round": r.get("round", 1),
            "current_node": r.get("current_node") or (r.get("note") if r["status"] == "queued" else None),
            "can_upload": status == "awaiting_applicant",
            "demo_upload_available": status == "awaiting_applicant" and bool(store.demo_upload_files(app_id))
            and r.get("round", 1) == 1,
            "can_retry_score": status == "awaiting_underwriter" and bool(risk and risk["status"] != "ok"),
            "blocked_reason": r.get("blocked_reason")}


def files_view(app_id: str) -> list[dict[str, Any]]:
    from loan_agents import service
    v = service.view(app_id)
    if not v.exists:
        return []
    cls = {x.doc_id: x for x in (v.values.get("intake").classifications if v.values.get("intake") else [])}
    out = []
    for d in v.values.get("documents", []):
        k = cls.get(d.doc_id)
        out.append({"doc_id": d.doc_id, "filename": d.filename, "round": d.round,
                    "doc_type": k.doc_type if k else None, "method": k.method if k else None,
                    "confidence": k.confidence if k else None, "pages": d.pages, "pii_masked": d.pii_masked,
                    "injection": d.injection_suspected, "needs_review": d.needs_human_review})
    return sorted(out, key=lambda f: (f["round"], f["filename"]))


def case_bundle(app_id: str) -> dict[str, Any]:
    with db.read() as c:
        app = db.one_row(c, "SELECT * FROM application WHERE app_id = ?", (app_id,))
        if not app:
            raise HTTPException(404, f"Application {app_id} not found")
        steps = db.all_rows(c, "SELECT step, position, status, note FROM workflow_step WHERE app_id = ? ORDER BY position", (app_id,))
        # A failed score does not stop the case, so the decision step is shown as needing attention (yellow).
        # Only the API response changes; the stored status stays 'current'.
        if any(s["step"] == "risk" and s["status"] == "failed" for s in steps):
            for s in steps:
                if s["step"] == "decision" and s["status"] == "current":
                    s["status"] = "attention"
                    s["note"] = "Score unavailable: check the memo and the risk score before you decide"
        docs = db.all_rows(
            c, "SELECT d.doc_type, r.display_name, d.status, d.received_count, d.required_count, d.finding_note, d.attention "
               "FROM application_document d LEFT JOIN required_document r ON r.product = ? AND r.doc_type = d.doc_type "
               "WHERE d.app_id = ? ORDER BY r.rowid", (app["product"], app_id))
        findings = db.all_rows(
            c, "SELECT finding_id, kind, check_name, result, severity, computed_value, threshold, unit, clause_no, "
               "policy_version, policy_text, detail FROM finding WHERE app_id = ? ORDER BY rowid", (app_id,))
        chunks = db.all_rows(
            c, "SELECT rank, score, used, chroma_chunk_id, clause_no, policy_version, section_path, page_no, chunk_text "
               "FROM retrieved_chunk WHERE app_id = ? ORDER BY rank", (app_id,))
        for ch in chunks:
            ch["used"] = bool(ch["used"])
        fairness = None
        memo = _memo_view(c, app_id)
        if memo:
            fairness = db.one_row(c, "SELECT * FROM fairness_check WHERE memo_id = ?", (memo["memo_id"],))
        decision = decision_view(c, app_id)
        block = decision_block_reason(c, app)
        reason_codes = db.all_rows(c, "SELECT reason_code AS code, label, clause_no, policy_version FROM reason_code WHERE active = 1 ORDER BY rowid")
        applies = {f["rule_id"] for f in db.all_rows(
            c, "SELECT f.rule_id FROM finding f WHERE f.app_id = ? AND f.kind = 'policy_check' AND f.result = 'deviation' "
               "AND EXISTS (SELECT 1 FROM retrieved_chunk r WHERE r.finding_id = f.finding_id AND r.used = 1)", (app_id,))}
        for r in reason_codes:
            r["applies"] = r["code"] in applies
        request = _request_view(c, app_id)
        risk = _risk_view(c, app_id)
        copilot = copilot_view(c, app_id)

    gaps = [d for d in docs if d["status"] in GAP_STATUSES]
    banner = None
    if decision and decision["outcome"] == "sent_back":
        banner = {"kind": "warn", "lead": "Sent back for more information:", "text": decision["rationale"]}
    elif gaps:
        n = len(gaps)
        banner = {"kind": "bad", "lead": "Cannot proceed:",
                  "text": f"{n} required document{'s are' if n != 1 else ' is'} missing or unreadable. Review the draft request below and "
                          "hand it to the relationship manager. The copilot never contacts the applicant itself."}
    else:
        deviations = [f["detail"] for f in findings if f["result"] == "deviation" and f["detail"]]
        if deviations:
            banner = {"kind": "warn", "lead": "Needs your attention:", "text": join_phrases(deviations) + "."}

    if app["stage"] == "decided" and decision and decision["outcome"] != "sent_back":
        state = "decided"
    elif gaps:
        state = "missing"
    elif app["stage"] in DECIDABLE_STAGES:
        state = "ready"
    else:
        state = "working"

    for d in docs:
        d["attention"] = bool(d["attention"])
    app["stage_label"] = STAGE_LABELS.get(app["stage"], app["stage"])
    app["state"] = state
    with db.read() as rc:
        row = rc.execute("SELECT route, score, reasons FROM routing_decision WHERE app_id = ?", (app_id,)).fetchone()
    routing = None if row is None else {"route": row["route"], "score": row["score"],
                                        "reasons": row["reasons"].split("\n") if row["reasons"] else []}
    return {
        "application": app, "steps": steps, "banner": banner, "documents": docs, "findings": findings, "chunks": chunks,
        "routing": routing,
        "risk": risk, "memo": memo, "fairness": fairness, "request": request, "decision": decision,
        "decision_open": block is None, "decision_block_reason": block, "reason_codes": reason_codes,
        "copilot": copilot, "files": files_view(app_id),
    }
