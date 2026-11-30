"""Projector: writes the agent workflow's state into copilot.db, the database the underwriter workbench reads.

The workbench (services/workbench) never runs agents itself and never reads Chroma or the bank APIs; it
shows exactly what the workflow produced. `project(ref, state, next_node)` is called after every LangGraph
node (service.py streams the state) and rewrites that application's rows; it is idempotent. Append-only
engine events (audit log, guardrail results) are copied once, tracked by counters in copilot_run.

Mapping (engine -> table): LOS record -> application; IntakeResult -> application_document, document_file,
applicant_request, finding(kind=missing_doc); IntelligenceResult -> derived_metric, extracted_field,
finding(kind=mismatch); PolicyResult -> finding(kind=policy_check), retrieved_chunk; ScorecardResult ->
risk_result; CreditMemo -> memo, memo_claim, fairness_check; HumanDecision + LosWriteResult -> decision,
decision_reason; AuditEvent -> audit_event, cost_record; GuardrailResult -> guardrail_event.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from loan_agents.common.ops_config import cost_inr
from loan_agents.common.settings import CONFIG_DIR, PROJECT_ROOT, get_settings

SCHEMA = PROJECT_ROOT / "services" / "workbench" / "backend" / "app" / "schema.sql"
# Tables added after the first release. Run on every start, so existing volumes get them too.
MIGRATIONS = """
CREATE TABLE IF NOT EXISTS routing_decision (        -- confidence routing: LOW_CONFIDENCE goes to a person
  app_id      TEXT PRIMARY KEY REFERENCES application(app_id),
  route       TEXT NOT NULL CHECK (route IN ('STANDARD','LOW_CONFIDENCE')),
  score       REAL NOT NULL,
  reasons     TEXT,
  updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memo_fact (                -- the facts the memo may cite (F01, F31, ...), per memo
  memo_id       TEXT NOT NULL REFERENCES memo(memo_id),
  fact_id       TEXT NOT NULL,
  name          TEXT NOT NULL,
  value         TEXT NOT NULL,
  source_label  TEXT NOT NULL,
  PRIMARY KEY (memo_id, fact_id)
);
CREATE TABLE IF NOT EXISTS memo_claim_fact (          -- which facts a memo sentence cites
  claim_id  TEXT NOT NULL REFERENCES memo_claim(claim_id),
  fact_id   TEXT NOT NULL,
  PRIMARY KEY (claim_id, fact_id)
);
"""
PRODUCT = "working_capital_loan"
GRAPH_VERSION = "graph-2026.11"
_lock = threading.RLock()

STEP_KEYS = ["intake", "documents", "policy", "risk", "memo", "decision"]
NODE_STAGE = {"load": "intake", "intake": "intake", "await_applicant": "documents_missing", "doc_intel": "document_check",
              "policy": "policy_check", "scorecard": "risk_scoring", "memo": "memo_drafting",
              "human_gate": "awaiting_decision", "action": "awaiting_decision", "await_ops": "decided"}
NODE_STEP = {"load": "intake", "intake": "intake", "await_applicant": "intake", "doc_intel": "documents",
             "policy": "policy", "scorecard": "risk", "memo": "memo", "human_gate": "decision", "action": "decision",
             "await_ops": "decision"}
NODE_LABEL = {"load": "Loading application and documents", "intake": "Intake agent", "await_applicant": "Waiting for documents",
              "doc_intel": "Document Intelligence agent", "policy": "Policy agent (rules + RAG)",
              "scorecard": "Risk scorecard", "memo": "Credit memo agent", "human_gate": "Underwriter decision",
              "action": "Action agent (LOS write)", "await_ops": "LOS retry"}
ACTOR = {"orchestrator": ("workflow", "LangGraph orchestrator"), "intake": ("agent", "Intake agent"),
         "doc_intel": ("agent", "Document Intelligence agent"), "policy": ("agent", "Policy agent"),
         "scorecard": ("tool", "Risk scorecard API"), "memo": ("agent", "Credit memo agent"),
         "action": ("agent", "Action agent"), "loader": ("workflow", "Loader")}
GUARD_KIND = {"pii": "pii_masking", "injection": "prompt_injection", "fairness_input": "fair_lending_lint",
              "fairness": "fair_lending_lint", "grounding": "ungrounded_answer", "clause_mapping": "ungrounded_answer",
              "limits": "action_limit", "human_gate": "action_limit", "no_decision_to_customer": "out_of_scope",
              "scorecard_inputs": "action_limit", "scorecard_unavailable": "action_limit"}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def db_path() -> Path:
    return get_settings().workbench_db


def connect(path: Path | None = None) -> sqlite3.Connection:
    p = path or db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=15, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


@contextmanager
def write():
    with _lock:
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()


def _ins(c, table: str, **cols) -> None:
    c.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})", list(cols.values()))


def _upsert(c, table: str, key: tuple[str, ...], **cols) -> None:
    names = list(cols)
    upd = ", ".join(f"{n}=excluded.{n}" for n in names if n not in key)
    c.execute(f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)}) "
              f"ON CONFLICT({', '.join(key)}) DO UPDATE SET {upd}", list(cols.values()))


# --------------------------------------------------------------------------- set-up
def rules_cfg() -> dict:
    return yaml.safe_load((CONFIG_DIR / "policy_rules.yaml").read_text())


def checklist_items() -> list[dict]:
    cfg = yaml.safe_load((CONFIG_DIR / "doc_types.yaml").read_text())["checklist"]
    seen, out = set(), []
    for group in ("common", "pvt_ltd", "llp", "partnership", "unknown"):
        for it in cfg.get(group) or []:
            if it["item_id"] not in seen:
                seen.add(it["item_id"])
                out.append(it)
    return out


def _required(it: dict) -> int:
    return int(it.get("min_months") or it.get("min_quarters") or it.get("min_years") or 1)


def init(reset: bool = False) -> None:
    """Create copilot.db (schema from the workbench) and load reference data: users, checklist, reasons."""
    p = db_path()
    if reset:
        for suffix in ("", "-wal", "-shm"):
            Path(str(p) + suffix).unlink(missing_ok=True)
    fresh = not p.exists()
    conn = connect(p)
    try:
        if fresh:
            conn.executescript(SCHEMA.read_text(encoding="utf-8"))
        conn.executescript(MIGRATIONS)
    finally:
        conn.close()
    users = yaml.safe_load((CONFIG_DIR / "users.yaml").read_text())["users"]
    rc = rules_cfg()
    with write() as c:
        for uid, u in users.items():
            _upsert(c, "app_user", ("user_id",), user_id=uid, display_name=u["name"], role=u["role"], active=1)
        _upsert(c, "app_user", ("user_id",), user_id="RM-201", display_name="Relationship manager (demo)",
                role="relationship_manager", active=1)
        for it in checklist_items():
            _upsert(c, "required_document", ("product", "doc_type"), product=PRODUCT, doc_type=it["item_id"],
                    display_name=it["label"], min_count=_required(it), period_months=it.get("min_months"))
        _upsert(c, "required_document", ("product", "doc_type"), product=PRODUCT, doc_type="other_documents",
                display_name="Other documents received (not on the checklist)", min_count=0, period_months=None)
        for r in rc["rules"]:
            if r["severity"] != "info":
                _upsert(c, "reason_code", ("reason_code",), reason_code=r["rule_id"], label=r["description"],
                        clause_no=r["clause_id"], policy_version=rc["manual_version"], active=1)


def load_eval_report(report: Path) -> bool:
    """Load eval/results/report.json (written by `make eval`) into the eval tables, once."""
    if not report.exists():
        return False
    data = json.loads(report.read_text())
    cases = data.get("cases", {})
    with write() as c:
        if c.execute("SELECT COUNT(*) FROM eval_run").fetchone()[0]:
            return False
        for kind, rows in (("completeness", cases.get("completeness", [])), ("citation", cases.get("retrieval", [])),
                           ("guardrail", cases.get("guardrails", [])),
                           ("fairness", [{"case": x["case"], "expected": "pass", "actual": x["passed"], "correct": x["passed"]}
                                         for x in cases.get("curveball", [])])):
            if not rows:
                continue
            cur = c.execute("INSERT INTO eval_run (kind, test_set_version, notes) VALUES (?, ?, ?)",
                            (kind, "eval-2026.11", f"loaded from {report.name}"))
            c.executemany("INSERT INTO eval_result (run_id, case_id, expected, actual, correct) VALUES (?, ?, ?, ?, ?)",
                          [(cur.lastrowid, str(x["case"]), json.dumps(x.get("expected"), default=str),
                            json.dumps(x.get("actual"), default=str), int(bool(x["correct"]))) for x in rows])
    return True


def _working_days_after(start: datetime, days: int) -> datetime:
    d = start
    while days:
        d += timedelta(days=1)
        if d.weekday() < 5:
            days -= 1
    return d


def sync_applications(los_apps: list[dict], index: dict, assign_to: str = "uw-01") -> int:
    """Register LOS applications that have a document dossier. The SLA clock starts when the workbench
    first sees the application (demo: staggered over the last few hours so the queue has a realistic spread)."""
    now = datetime.now(timezone.utc)
    n = 0
    with write() as c:
        known = {r["app_id"] for r in c.execute("SELECT app_id FROM application")}
        for i, a in enumerate(sorted(los_apps, key=lambda a: a["app_id"])):
            if a["app_id"] not in index:
                continue
            if a["app_id"] in known:
                c.execute("UPDATE application SET requested_amount = ?, business_name = ? WHERE app_id = ?",
                          (a["requested_amount"], a["business_name"], a["app_id"]))
                continue
            submitted = now - timedelta(minutes=37 * (len(los_apps) - i))
            _ins(c, "application", app_id=a["app_id"], business_name=a["business_name"], product=PRODUCT,
                 tenor_months=a.get("tenor_months", 12), requested_amount=a["requested_amount"], stage="intake",
                 submitted_at=submitted.strftime("%Y-%m-%dT%H:%M:%SZ"),
                 sla_due_at=_working_days_after(submitted, 3).strftime("%Y-%m-%dT%H:%M:%SZ"), assigned_to=assign_to)
            for pos, step in enumerate(STEP_KEYS, 1):
                _ins(c, "workflow_step", app_id=a["app_id"], step=step, position=pos, status="waiting",
                     note="Not ready" if step == "decision" else "Waiting")
            _ins(c, "copilot_run", app_id=a["app_id"], status="not_started", note="Not yet processed")
            n += 1
    return n


def set_run(ref: str, status: str, note: str | None = None, current_node: str | None = None,
            blocked_reason: str | None = None) -> None:
    with write() as c:
        c.execute("UPDATE copilot_run SET status = ?, note = ?, current_node = ?, blocked_reason = ?, updated_at = ? "
                  "WHERE app_id = ?", (status, note, current_node, blocked_reason, _now(), ref))


def reset_application(ref: str) -> None:
    """Remove every engine-derived row for one application (audit_event is append-only and is kept)."""
    with write() as c:
        _clear(c, ref, full=True)
        c.execute("UPDATE application SET stage = 'intake' WHERE app_id = ?", (ref,))
        c.execute("UPDATE workflow_step SET status = 'waiting', note = CASE WHEN step = 'decision' THEN 'Not ready' "
                  "ELSE 'Waiting' END WHERE app_id = ?", (ref,))
        c.execute("UPDATE copilot_run SET status = 'running', note = 'Running: Intake agent', current_node = 'Intake agent', "
                  "blocked_reason = NULL, round = 1, updated_at = ? WHERE app_id = ?", (_now(), ref))


def _clear(c, ref: str, full: bool) -> None:
    memos = [r["memo_id"] for r in c.execute("SELECT memo_id FROM memo WHERE app_id = ?", (ref,))]
    for mid in memos:
        c.execute("DELETE FROM fairness_check WHERE memo_id = ?", (mid,))
        c.execute("DELETE FROM memo_claim_fact WHERE claim_id IN (SELECT claim_id FROM memo_claim WHERE memo_id = ?)", (mid,))
        c.execute("DELETE FROM memo_claim WHERE memo_id = ?", (mid,))
        if full:
            c.execute("DELETE FROM memo_revision WHERE memo_id = ?", (mid,))
            c.execute("DELETE FROM memo_fact WHERE memo_id = ?", (mid,))
    if full:
        c.execute("DELETE FROM memo WHERE app_id = ?", (ref,))
        c.execute("DELETE FROM decision_reason WHERE app_id = ?", (ref,))
        c.execute("DELETE FROM decision WHERE app_id = ?", (ref,))
        c.execute("DELETE FROM applicant_request WHERE app_id = ?", (ref,))
        c.execute("DELETE FROM risk_result WHERE app_id = ?", (ref,))
        c.execute("DELETE FROM cost_record WHERE app_id = ?", (ref,))
        c.execute("DELETE FROM routing_decision WHERE app_id = ?", (ref,))
        c.execute("DELETE FROM guardrail_event WHERE app_id = ?", (ref,))
        c.execute("UPDATE copilot_run SET audit_synced = 0, guardrails_synced = 0 WHERE app_id = ?", (ref,))
    c.execute("DELETE FROM retrieved_chunk WHERE app_id = ?", (ref,))
    c.execute("DELETE FROM finding WHERE app_id = ?", (ref,))
    c.execute("DELETE FROM derived_metric WHERE app_id = ?", (ref,))
    files = [r["file_id"] for r in c.execute(
        "SELECT f.file_id FROM document_file f JOIN application_document d ON d.app_doc_id = f.app_doc_id "
        "WHERE d.app_id = ?", (ref,))]
    for fid in files:
        c.execute("DELETE FROM extracted_field WHERE file_id = ?", (fid,))
        c.execute("UPDATE memo_claim SET file_id = NULL WHERE file_id = ?", (fid,))
        c.execute("DELETE FROM document_file WHERE file_id = ?", (fid,))
    c.execute("DELETE FROM application_document WHERE app_id = ?", (ref,))


# --------------------------------------------------------------------------- projection
def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    return v if isinstance(v, (int, float)) else None


def _run_status(state: dict, next_node: str | None) -> tuple[str, str]:
    st = state.get("status")
    if next_node and next_node not in ("human_gate", "await_applicant", "await_ops"):
        return "running", f"Running: {NODE_LABEL.get(next_node, next_node)}"
    if st == "AWAITING_APPLICANT":
        return "awaiting_applicant", "Waiting for applicant documents"
    if st == "AWAITING_UNDERWRITER":
        return "awaiting_underwriter", "Memo ready: awaiting the underwriter"
    if st == "WRITTEN_TO_LOS":
        return "done", "Decision recorded in the LOS"
    if next_node == "await_ops" or (state.get("los_result") and state["los_result"].status == "FAILED"):
        return "awaiting_ops", "LOS write failed: retry from the decision card"
    if st == "NEEDS_HUMAN":
        return "needs_human", f"Needs a person: {state.get('status_reason') or 'see the agent trace'}"
    return "running", "Running"


def project(ref: str, state: dict, next_node: str | None = None) -> None:
    if not state or "application" not in state and "intake" not in state:
        return
    with write() as c:
        if not c.execute("SELECT 1 FROM application WHERE app_id = ?", (ref,)).fetchone():
            return
        _project(c, ref, state, next_node)


def _project(c, ref: str, state: dict, next_node: str | None) -> None:
    rc = rules_cfg()
    status, note = _run_status(state, next_node)
    blocked = state.get("status_reason") if str(state.get("status_reason", "")).startswith("decision blocked") else None
    c.execute("UPDATE copilot_run SET status = ?, note = ?, round = ?, current_node = ?, blocked_reason = ?, "
              "updated_at = ? WHERE app_id = ?",
              (status, note, state.get("round", 1), NODE_LABEL.get(next_node) if status == "running" else None,
               blocked, _now(), ref))

    # ---- stage + stepper
    st = state.get("status")
    if st == "AWAITING_APPLICANT":
        stage = "documents_missing"
    elif st == "AWAITING_UNDERWRITER":
        stage = "awaiting_decision"
    elif st == "WRITTEN_TO_LOS" or state.get("los_result"):
        stage = "decided"
    elif next_node:
        stage = NODE_STAGE.get(next_node, "intake")
    else:
        stage = c.execute("SELECT stage FROM application WHERE app_id = ?", (ref,)).fetchone()["stage"]
    c.execute("UPDATE application SET stage = ? WHERE app_id = ?", (stage, ref))
    _steps(c, ref, state, next_node)

    _clear(c, ref, full=False)
    _routing(c, ref, state)
    docs = state.get("documents") or []
    intake, intel, pol = state.get("intake"), state.get("intelligence"), state.get("policy")

    # ---- documents
    app_doc_of: dict[str, str] = {}
    if intake:
        flagged = {d for f in (intel.flags if intel else []) for d in f.evidence_doc_ids}
        cls = {x.doc_id: x for x in intake.classifications}
        labels = {it["item_id"]: it for it in checklist_items()}
        for item in intake.checklist:
            adid = f"{ref}:{item.item_id}"
            req = _required(labels.get(item.item_id, {}))
            got = min(len(item.matched_doc_ids), req) if item.status.value != "missing" else 0
            stt = {"present": "received", "insufficient": "partial", "missing": "missing"}[item.status.value]
            _ins(c, "application_document", app_doc_id=adid, app_id=ref, doc_type=item.item_id, status=stt,
                 received_count=got if stt != "received" else req, required_count=req, finding_note=item.detail,
                 attention=int(bool(flagged & set(item.matched_doc_ids))))
            for did in item.matched_doc_ids:
                app_doc_of.setdefault(did, adid)
        others = [d for d in docs if d.doc_id not in app_doc_of]
        if others:
            adid = f"{ref}:other_documents"
            _ins(c, "application_document", app_doc_id=adid, app_id=ref, doc_type="other_documents", status="received",
                 received_count=0, required_count=0,
                 finding_note="; ".join(f"{d.filename} ({cls[d.doc_id].doc_type if d.doc_id in cls else 'unclassified'})"
                                        for d in others)[:500], attention=0)
            for d in others:
                app_doc_of[d.doc_id] = adid
        for d in docs:
            if d.doc_id not in app_doc_of:
                continue
            k = cls.get(d.doc_id)
            fid = f"{ref}:{d.doc_id}"
            _ins(c, "document_file", file_id=fid, app_doc_id=app_doc_of[d.doc_id], storage_uri=f"dms://{ref}/{d.doc_id}",
                 page_count=d.pages, readability=0.3 if d.needs_human_review else 1.0,
                 detected_type=k.doc_type if k else None, type_confidence=k.confidence if k else None)
            for name, f in (d.fields or {}).items():
                v = f.get("normalized_value") if isinstance(f, dict) else None
                if isinstance(v, (int, float)) and not isinstance(v, bool) and not name.startswith("_"):
                    _ins(c, "extracted_field", field_id=f"{fid}:{name}", file_id=fid, field_name=name,
                         value_text=str(v), value_num=v, period=None, page_no=f.get("page"),
                         confidence=f.get("confidence"), source="recomputed")
        for i, g in enumerate([x for x in intake.checklist if x.mandatory and x.status.value != "present"], 1):
            _ins(c, "finding", finding_id=f"{ref}:gap:{g.item_id}", app_id=ref, kind="missing_doc", rule_id=None,
                 check_name=g.label, result="deviation", severity="high", detail=g.detail,
                 ruleset_version=rc["policy_version"])
        if intake.has_blocking_gaps and intake.applicant_request_draft:
            rid = f"{ref}:r{state.get('round', 1)}"
            if not c.execute("SELECT 1 FROM applicant_request WHERE request_id = ?", (rid,)).fetchone():
                _ins(c, "applicant_request", request_id=rid, app_id=ref,
                     subject=f"Documents needed for your working-capital application {ref}",
                     body=intake.applicant_request_draft,
                     missing_items=json.dumps([x.label for x in intake.checklist
                                               if x.mandatory and x.status.value != "present"]))

    # ---- metrics + mismatch flags
    if intel:
        for k, v in intel.metrics.model_dump().items():
            if _num(v) is not None:
                _ins(c, "derived_metric", app_id=ref, metric=k, value=v, unit=None, formula_version="dossier-v1")
        for i, f in enumerate(intel.flags, 1):
            _ins(c, "finding", finding_id=f"{ref}:flag:{i}", app_id=ref, kind="mismatch", rule_id=f.rule,
                 check_name=f"Cross-document check: {f.rule.replace('_', ' ').lower()}", result="deviation",
                 severity="high" if f.severity.value == "high" else "warn", detail=f.detail,
                 ruleset_version=rc["policy_version"])

    # ---- policy findings + the clause passages they cite
    if pol:
        order = sorted(pol.findings, key=lambda f: (f.status.value == "PASS", f.rule_id))
        for rank, f in enumerate(order, 1):
            fid = f"{ref}:{f.rule_id}"
            result = ("pass" if f.status.value == "PASS" else "info" if f.severity.value == "info"
                      else "deviation")
            sev = ("info" if result in ("pass", "info") else "high" if f.severity.value == "hard_reject" else "warn")
            actual = "yes" if f.actual is True else "no" if f.actual is False else f.actual
            detail = f.explanation or ""
            if not f.citation_verified:
                detail += " Citation NOT verified in the policy index: cannot be used as a rejection reason."
            if isinstance(f.actual, bool) or f.actual is None:
                detail = f"Actual: {actual if actual is not None else 'not available'}. " + detail
            _ins(c, "finding", finding_id=fid, app_id=ref, kind="policy_check", rule_id=f.rule_id,
                 check_name=f.description, result=result, severity=sev, computed_value=_num(f.actual),
                 threshold=_num(f.threshold), unit=None, clause_no=f.clause_id, policy_version=f.policy_version,
                 policy_text=f.quoted_text, detail=detail.strip()[:900], ruleset_version=rc["policy_version"])
            if f.clause_text:
                _ins(c, "retrieved_chunk", app_id=ref, finding_id=fid, query_text=(f.query or f.description)[:300],
                     rank=rank, score=f.retrieval_score, used=int(bool(f.citation_verified)),
                     chroma_chunk_id=f.chunk_id or f"{f.policy_version}:{f.clause_id}:{rank}",
                     doc_id="CREDIT_POLICY_MANUAL", clause_no=f.clause_id or "-", policy_version=f.policy_version or "-",
                     section_path=f.section_title, page_no=f.page, chunk_text=f.clause_text)

    # ---- risk score
    sc = state.get("scorecard")
    if sc:
        _upsert(c, "risk_result", ("app_id",), app_id=ref, score=sc.score, band=sc.risk_band,
                scorecard_version=sc.scorecard_version or "unavailable",
                reason_codes=json.dumps([{"code": r.code, "text": r.description, "points": r.points}
                                         for r in sc.reason_codes]) if sc.status == "SCORED" else
                json.dumps([{"code": sc.error.type.value, "text": sc.error.message}] if sc.error else []),
                status="ok" if sc.status == "SCORED" else "error", called_at=_now())
        _health(c, "risk_scorecard", "ok" if sc.status == "SCORED" else "down",
                None if sc.status == "SCORED" else f"{ref}: {sc.error.type.value} after {sc.error.attempts} attempt(s)",
                sc.error.elapsed_ms if sc.error else None)
    if pol is not None:
        _health(c, "policy_rag", "ok" if any(f.citation_verified for f in pol.findings) else "down",
                None if any(f.citation_verified for f in pol.findings) else f"{ref}: no citation could be verified")

    # ---- memo
    memo = state.get("credit_memo")
    if memo:
        _memo(c, ref, state, memo)

    # ---- decision
    _decision(c, ref, state)

    # ---- append-only events
    _events(c, ref, state)


def _steps(c, ref: str, state: dict, next_node: str | None) -> None:
    intake, intel, pol, sc, memo = (state.get(k) for k in ("intake", "intelligence", "policy", "scorecard", "credit_memo"))
    st = state.get("status")
    steps: dict[str, tuple[str, str]] = {k: ("waiting", "Waiting") for k in STEP_KEYS}
    steps["decision"] = ("waiting", "Not ready")
    if intake:
        n = len(intake.classifications)
        gaps = [x for x in intake.checklist if x.mandatory and x.status.value != "present"]
        steps["intake"] = (("current", f"{n} files classified; {len(gaps)} item(s) missing") if gaps
                           else ("done", f"{n} files classified; checklist complete"))
    if intel:
        steps["documents"] = ("done", f"Extracted and cross-checked; {len(intel.flags)} flag(s)")
    if pol:
        dev = sum(f.status.value != "PASS" and f.severity.value != "info" for f in pol.findings)
        steps["policy"] = ("done", f"{len(pol.findings)} rules checked; {dev} deviation(s); {pol.recommendation.value}")
    if sc and not (intake and intake.has_blocking_gaps):
        steps["risk"] = (("done", f"Scorecard returned {sc.score} ({sc.risk_band})") if sc.status == "SCORED"
                         else ("failed", f"Score unavailable: {sc.error.type.value if sc.error else ''}"))
    if memo:
        steps["memo"] = ("done", f"Memo v{memo.version} {memo.status.replace('_', ' ').lower()}")
    if st == "AWAITING_UNDERWRITER":
        steps["decision"] = ("current", "Approve, send back or reject")
    elif st == "WRITTEN_TO_LOS":
        d = state.get("human_decision")
        steps["decision"] = ("done", f"{d.decision.value.replace('_', ' ').title()} by {d.approver_id}" if d else "Done")
    elif state.get("los_result") and state["los_result"].status == "FAILED":
        steps["decision"] = ("failed", "Decision saved; LOS write failed")
    if next_node and next_node in NODE_STEP and next_node not in ("human_gate", "await_applicant", "await_ops"):
        k = NODE_STEP[next_node]
        steps[k] = ("current", f"{NODE_LABEL[next_node]} running")
    for k, (s, n) in steps.items():
        c.execute("UPDATE workflow_step SET status = ?, note = ? WHERE app_id = ? AND step = ?", (s, n, ref, k))


FACT_LABEL = {"application": "LOS", "LOS application": "LOS", "doc_intel:bank_statement": "Bank statements",
              "doc_intel:gst_return": "GST returns", "doc_intel:itr": "ITR", "doc_intel": "Document check",
              "doc_intel:incorporation": "Incorporation", "bureau": "Bureau", "core_banking": "Core banking",
              "rules": "Rules engine", "intake:KYC": "KYC"}


def _source_label(f) -> str:
    return FACT_LABEL.get(f.source, f.source.split(":")[0].replace("_", " ").title())


def _evidence(fact_ids: list[str], facts: dict) -> str | None:
    labels = []
    for fid in fact_ids:
        f = facts.get(fid)
        if not f:
            continue
        src = _source_label(f)
        if src not in labels:
            labels.append(src)
    return (" · ".join(labels) + f" ({', '.join(fact_ids)})") if labels else None


def _memo(c, ref: str, state: dict, memo) -> None:
    from loan_agents.agents.memo import build_facts
    facts = {f.fact_id: f for f in build_facts(state)}
    mid = f"{ref}:m{memo.version}:r{state.get('round', 1)}"
    ev = [e for e in state.get("audit_log", []) if e.actor == "memo" and e.step == "draft_and_guard"]
    step = [e for e in state.get("audit_log", []) if e.step == "step:memo"]
    last = ev[-1] if ev else None
    if not c.execute("SELECT 1 FROM memo WHERE memo_id = ?", (mid,)).fetchone():
        _ins(c, "memo", memo_id=mid, app_id=ref, version=c.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 FROM memo WHERE app_id = ?", (ref,)).fetchone()[0],
             status="draft", prompt_version=(last.prompt_version if last else None) or "memo_draft",
             model_name=(last.model if last else None) or "offline-template",
             generation_seconds=round((step[-1].latency_ms or 0) / 1000, 2) if step else None, ai_disclosure=1)
    pol = state["policy"]
    pos = 0
    for f in facts.values():
        c.execute("INSERT OR REPLACE INTO memo_fact (memo_id, fact_id, name, value, source_label) VALUES (?, ?, ?, ?, ?)",
                  (mid, f.fact_id, f.name, f.value, _source_label(f)))

    def claim(section, text, clause=None, fact_ids=(), finding=None):
        nonlocal pos
        pos += 1
        claim_id = f"{mid}:{pos}"
        _ins(c, "memo_claim", claim_id=claim_id, memo_id=mid, section=section, position=pos, claim_text=text,
             clause_no=clause, policy_version=pol.findings[0].policy_version if clause and pol.findings else None,
             evidence_label=_evidence(list(fact_ids), facts), finding_id=finding)
        for fid in dict.fromkeys(fact_ids):
            c.execute("INSERT OR REPLACE INTO memo_claim_fact (claim_id, fact_id) VALUES (?, ?)", (claim_id, fid))

    claim("summary", memo.summary.text, fact_ids=memo.summary.fact_ids)
    for i in memo.strengths:
        claim("strengths", i.text, fact_ids=i.fact_ids)
    for i in memo.risks:
        claim("risks", i.text, fact_ids=i.fact_ids)
    by_rule = {f.rule_id: f for f in pol.findings}
    for d in memo.policy_deviations:
        f = by_rule.get(d.rule_id)
        claim("deviations", f"{d.rule_id}: {d.explanation}", clause=d.clause_id, fact_ids=d.fact_ids,
              finding=f"{ref}:{d.rule_id}" if f else None)
    claim("recommendation", f"Rules engine recommendation: {memo.recommendation.decision.value}.", fact_ids=["F50"])
    for r in memo.recommendation.reasons:
        m = re.search(r"under clause (\S+?)\.?$", r.text)
        claim("recommendation", r.text, clause=m.group(1) if m else None, fact_ids=r.fact_ids)
    for cond in memo.recommendation.conditions:
        claim("recommendation", f"Condition: {cond}")
    for e in memo.grounding_errors:
        claim("recommendation", f"Guardrail note ({memo.status.replace('_', ' ').lower()}): {e}")

    g = [x for x in state.get("guardrails", []) if x.stage == "memo"]
    fin = [x for x in g if x.name == "fairness_input"]
    outs = [x for x in g if x.name == "memo_output"]
    removed = 0
    if fin and fin[-1].action == "stripped":
        removed = max(1, fin[-1].detail.count("'") // 2)
    non_pass = [f for f in pol.findings if f.status.value != "PASS" and f.severity.value != "info"]
    attempts = 2 if any(x.action == "regenerated" for x in outs) else 1
    _upsert(c, "fairness_check", ("memo_id",), memo_id=mid, protected_attrs_in_input=removed, proxy_fields_excluded=1,
            reasons_mapped=sum(f.citation_verified for f in non_pass), reasons_total=len(non_pass),
            lint_passed=int(not outs or outs[-1].passed or outs[-1].action != "blocked"),
            regenerations=min(2, attempts - 1), checked_at=_now())


def _routing(c, ref: str, state: dict) -> None:
    r = state.get("routing")
    if r:
        _upsert(c, "routing_decision", ("app_id",), app_id=ref, route=r["route"], score=r["score"],
                reasons="\n".join(r.get("reasons") or []) or None, updated_at=_now())


def _decision(c, ref: str, state: dict) -> None:
    d, lr, st = state.get("human_decision"), state.get("los_result"), state.get("status")
    if d is None:
        return
    current = (d.decision.value in ("APPROVE", "APPROVE_WITH_CONDITIONS", "REJECT") and lr is not None) or \
              (d.decision.value == "SEND_BACK" and st == "AWAITING_APPLICANT")
    if not current:
        c.execute("DELETE FROM decision_reason WHERE app_id = ?", (ref,))
        c.execute("DELETE FROM decision WHERE app_id = ?", (ref,))
        return
    outcome = {"APPROVE": "approved", "APPROVE_WITH_CONDITIONS": "approved", "REJECT": "rejected",
               "SEND_BACK": "sent_back"}[d.decision.value]
    los = "pending" if lr is None else "sent" if lr.verified else "failed"
    if d.decision.value == "SEND_BACK":
        los = "sent"
    c.execute("DELETE FROM decision_reason WHERE app_id = ?", (ref,))
    _upsert(c, "decision", ("app_id",), app_id=ref, outcome=outcome,
            rationale=d.justification.strip() or f"{d.decision.value} by {d.approver_id}",
            conditions="; ".join(d.conditions) or None,
            approved_amount=int(d.approved_amount) if d.approved_amount and outcome == "approved" else None,
            decided_by=d.approver_id, approval_token=d.approval_token or f"NONE-{ref}-{state.get('round', 1)}",
            decided_at=d.decided_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            idempotency_key=lr.idempotency_key if lr else None, los_status=los,
            los_error=lr.error if lr and not lr.verified else None,
            los_pushed_at=_now() if lr and lr.verified else None)
    known = {r["reason_code"] for r in c.execute("SELECT reason_code FROM reason_code")}
    for code in d.reason_codes:
        if code in known:
            c.execute("INSERT OR IGNORE INTO decision_reason (app_id, reason_code) VALUES (?, ?)", (ref, code))


def _health(c, service: str, status: str, message: str | None, ms: int | None = None) -> None:
    last = c.execute("SELECT status FROM dependency_health WHERE service = ? ORDER BY health_id DESC LIMIT 1",
                     (service,)).fetchone()
    if last is None or last["status"] != status:
        _ins(c, "dependency_health", service=service, p95_ms=ms, status=status, message=message, at=_now())


def _events(c, ref: str, state: dict) -> None:
    row = c.execute("SELECT audit_synced, guardrails_synced FROM copilot_run WHERE app_id = ?", (ref,)).fetchone()
    a0, g0 = (row["audit_synced"], row["guardrails_synced"]) if row else (0, 0)
    events = state.get("audit_log") or []
    guards = state.get("guardrails") or []
    rc = rules_cfg()
    for e in events[a0:]:
        if e.step.startswith("step:"):
            continue
        kind, name = ACTOR.get(e.actor, ("human", f"{e.actor}"))
        pii = None
        inj = None
        if e.step == "load_application":
            m = re.search(r"PII masked: (\d+)", e.detail)
            pii = int(m.group(1)) if m else None
            inj = "blocked" if re.search(r"injection suspected in [1-9]", e.detail) else "clean"
        _ins(c, "audit_event", app_id=ref, event_at=e.ts.strftime("%Y-%m-%dT%H:%M:%SZ"), actor_type=kind,
             actor_name=name, action=(f"{e.step.replace('_', ' ')}: {e.detail}" if e.detail else e.step)[:1000],
             prompt_version=e.prompt_version, ruleset_version=rc["policy_version"] if e.actor == "policy" else None,
             policy_index_version=rc["manual_version"] if e.actor in ("policy", "memo") else None,
             scorecard_version=(state["scorecard"].scorecard_version if e.actor == "scorecard" and state.get("scorecard")
                                else None),
             graph_version=GRAPH_VERSION if kind == "workflow" else None, model_name=e.model,
             pii_tokens_masked=pii, injection_scan=inj)
        if e.model:  # every model call is costed (the offline writer costs nothing)
            _ins(c, "cost_record", app_id=ref, step=e.step, tokens_in=e.tokens or 0, tokens_out=0, ocr_pages=0,
                 cost_inr=cost_inr(e.tokens or 0))
    for g in guards[g0:]:
        kind = GUARD_KIND.get(g.name)
        if g.name == "memo_output":
            kind = "fair_lending_lint" if "prohibited" in g.detail else "ungrounded_answer"
        if kind is None:
            continue
        _ins(c, "guardrail_event", app_id=ref, kind=kind,
             blocked=int(not g.passed and g.action in ("blocked", "regenerated", "stripped", "flagged")),
             detail=f"[{g.stage}] {g.name}: {g.detail}"[:500], at=_now())
    c.execute("UPDATE copilot_run SET audit_synced = ?, guardrails_synced = ? WHERE app_id = ?",
              (len(events), len(guards), ref))
