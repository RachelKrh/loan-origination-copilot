"""Worked example: one loan application through the workflow, written with the db helper.

Application LN-2026-0421, Sundaram Textiles Pvt Ltd (synthetic). Every write goes through the helper in
backend/app/db.py:

    with db.write() as c:          # one writer at a time; commits at the end, rolls back on an error
        c.execute("INSERT ...", (values,))
        db.add_audit(c, app_id, actor_type, actor_name, action, **extra_columns)

    with db.read() as c:           # reads never block the writer
        rows = db.all_rows(c, "SELECT ...", (values,))

Keep each write short. Never call an LLM, OCR or another service inside a `with db.write()` block.
Times are written out so the example repeats exactly; the real workflow can leave created_at and event_at
out and let the database fill them.

Run it on a throwaway database:   cd ui_app/backend   then   python ../docs/workflow_example.py
"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from app import db  # noqa: E402

APP = "LN-2026-0421"
CUSTOMER = "CUST-0421"
ASSIGNEE = "UW-101"                     # in real life, an assignment rule picks the underwriter
BANK, GSTF, ITRF = "FILE-0421-BANK", "FILE-0421-GST", "FILE-0421-ITR"

# What the LOS returned when the application was created (step 0)
LOS_APPLICATION = {
    "app_id": APP, "customer_id": CUSTOMER, "business_name": "Sundaram Textiles Pvt Ltd", "product": "working_capital_loan",
    "tenor_months": 12, "requested_amount": 2200000, "stage": "intake", "status": "open",
    "submitted_at": "2026-11-23T09:12:00+00:00",
}

# Times used by each step (example only)
T = {
    "register": "2026-11-23T09:12:30Z", "protect": "2026-11-23T09:12:55Z", "classify": "2026-11-23T09:13:45Z",
    "gap": "2026-11-23T09:14:10Z", "resume": "2026-11-24T10:05:30Z", "complete": "2026-11-24T10:05:45Z",
    "context": "2026-11-24T10:06:10Z", "extract": "2026-11-24T10:07:00Z", "policy": "2026-11-24T10:07:35Z",
    "attach": "2026-11-24T10:08:10Z", "risk": "2026-11-24T10:08:20Z", "memo": "2026-11-24T10:10:52Z",
}

PIPELINE = [("intake", "current", "Registered"), ("documents", "waiting", "Waiting"), ("policy", "waiting", "Waiting"),
            ("risk", "waiting", "Waiting"), ("memo", "waiting", "Waiting"), ("decision", "waiting", "Not ready")]

REFERENCE_DOCUMENTS = [
    ("application_form", "Application form", 1, None), ("kyc", "KYC documents (owners)", 1, None),
    ("bank_statement", "Bank statements, 12 months", 12, 12), ("gst_return", "GST returns, 12 months", 12, 12),
    ("itr", "Income tax returns, 2 years", 2, 24), ("registration", "Business registration", 1, None),
]
REASON_CODES = [
    ("R-CHEQUE-RETURNS", "Cheque returns exceed guideline", "5.2.4"),
    ("R-TURNOVER-NOT-RECONCILED", "Turnover not reconciled", "6.1.1"),
    ("R-LIMIT-ABOVE-CAP", "Requested limit above exposure cap", "4.3.1"),
    ("R-VINTAGE-BELOW-MIN", "Business vintage below minimum", "3.1.2"),
]

# What the extraction step read from the documents (12 months: Nov 2025 to Oct 2026)
MONTHS = ["2025-11", "2025-12", "2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10"]
CREDITS = [2100000, 2200000, 2400000, 2500000, 2300000, 2200000, 2400000, 2600000, 2300000, 2200000, 2100000, 2300000]
BALANCES = [380000, 420000, 400000, 450000, 410000, 390000, 430000, 460000, 400000, 380000, 420000, 380000]
GST_TURNOVER = [2200000, 2300000, 2500000, 2600000, 2400000, 2300000, 2500000, 2700000, 2400000, 2300000, 2200000, 2600000]
GST_DELAY_DAYS = [0, 0, 35, 0, 0, 0, 0, 0, 0, 0, 0, 0]       # the January 2026 return was filed 35 days late

BATCH_1 = [  # the first upload: everything except the income tax returns
    dict(file_id="FILE-0421-FORM", doc_type="application_form", pages=3, readability=0.98, confidence=0.99, count=1, note="Signed, complete"),
    dict(file_id="FILE-0421-KYC", doc_type="kyc", pages=6, readability=0.96, confidence=0.97, count=1, note="Received"),
    dict(file_id=BANK, doc_type="bank_statement", pages=36, readability=0.97, confidence=0.99, count=12, note="12 months covered"),
    dict(file_id=GSTF, doc_type="gst_return", pages=24, readability=0.95, confidence=0.98, count=12, note="12 months covered"),
    dict(file_id="FILE-0421-REG", doc_type="registration", pages=2, readability=0.99, confidence=0.96, count=1, note="Received"),
]
BATCH_2 = [  # the next day
    dict(file_id=ITRF, doc_type="itr", pages=8, readability=0.96, confidence=0.98, count=2, note="FY2024-25 and FY2023-24 returns"),
]

CLAUSES = {  # what Chroma returned: clause number -> (section path, page, wording)
    "3.1.2": ("3 Eligibility > 3.1 Applicant > 3.1.2 Business vintage", 31,
              "The applicant business must have operated for not less than twenty-four months."),
    "4.3.1": ("4 Exposure > 4.3 Working capital > 4.3.1 Limit", 47,
              "Working-capital limits shall not exceed twenty per cent of verified annual credits."),
    "5.2.1": ("5 Conduct of account > 5.2 Cheque returns > 5.2.1 Monitoring", 61,
              "Cheque returns shall be reviewed monthly by the relationship manager."),
    "5.2.4": ("5 Conduct of account > 5.2 Cheque returns > 5.2.4 Guideline", 63,
              "(a) More than two returns in twelve months require documented justification. "
              "(b) Where returns exceed the guideline, approval is permitted with documented justification and senior sign-off."),
    "6.1.1": ("6 Verification > 6.1 Turnover > 6.1.1 Reconciliation", 71,
              "Declared turnover shall reconcile with bank credits within ten per cent."),
    "6.2.3": ("6 Verification > 6.2 GST > 6.2.3 Filing delays", 74,
              "Delay beyond thirty days shall be noted in the credit memo."),
}
HITS = [(1, 0.89, "5.2.4"), (2, 0.86, "6.1.1"), (3, 0.84, "4.3.1"), (4, 0.82, "3.1.2"), (5, 0.79, "6.2.3"), (6, 0.74, "5.2.1")]

# The policy checks: key, rule id, check name, metric, unit, threshold, result function, detail text
RULES = [
    ("VINTAGE", "R-BUSINESS-VINTAGE", "Minimum business vintage 2 years", "business_vintage_years", "years", 2,
     lambda v: "pass" if v >= 2 else "deviation", "Vintage {} years"),
    ("EXPOSURE", "R-EXPOSURE-CAP", "Loan within 20% of annual bank credits", "exposure_pct", "%", 20,
     lambda v: "pass" if v <= 20 else "deviation", "{:.1f}% of verified annual credits"),
    ("CHEQUE", "R-CHEQUE-RETURNS", "Cheque returns, last 12 months at most 2", "cheque_returns_12m", "returns", 2,
     lambda v: "pass" if v <= 2 else "deviation", "{} cheque returned in the last 12 months"),
    ("TURNOVER", "R-TURNOVER-RECON", "Turnover variance across sources under 10%", "turnover_variance_pct", "%", 10,
     lambda v: "pass" if v <= 10 else "deviation", "GST turnover and bank credits differ by {:.1f}%"),
    ("GST", "R-GST-FILING", "GST filings current", "max_gst_filing_delay_days", "days", 30,
     lambda v: "pass" if v <= 30 else "pass_with_note", "One return filed {} days late"),
]
SCORE_INPUTS = ["bureau_score", "business_vintage_years", "cheque_returns_12m", "turnover_variance_pct",
                "avg_balance_12m", "annual_bank_credits", "max_gst_filing_delay_days"]


# ---------------------------------------------------------------- setup (once)
def load_reference_data():
    """Reference data every application needs. Loaded once, not per application."""
    with db.write() as c:
        c.executemany("INSERT INTO app_user (user_id, display_name, role) VALUES (?, ?, ?)",
                      [("UW-101", "Senior underwriter", "senior_underwriter"),
                       ("RM-201", "Relationship manager", "relationship_manager")])
        c.executemany("INSERT INTO required_document (product, doc_type, display_name, min_count, period_months) "
                      "VALUES ('working_capital_loan', ?, ?, ?, ?)", REFERENCE_DOCUMENTS)
        c.executemany("INSERT INTO reason_code (reason_code, label, clause_no, policy_version) "
                      "VALUES (?, ?, ?, 'v7.2')", REASON_CODES)


# ---------------------------------------------------------------- step 1: register
def sla_due(submitted: datetime, working_days: int = 3) -> datetime:
    due = submitted
    while working_days:
        due += timedelta(days=1)
        if due.weekday() < 5:           # Monday to Friday
            working_days -= 1
    return due


def step1_register(los_app):
    """Copy the LOS application into copilot.db, create the six pipeline steps and the document checklist."""
    submitted = datetime.fromisoformat(los_app["submitted_at"])
    with db.write() as c:
        c.execute(
            "INSERT INTO application (app_id, business_name, product, tenor_months, requested_amount, "
            "stage, submitted_at, sla_due_at, assigned_to) VALUES (?, ?, ?, ?, ?, 'intake', ?, ?, ?)",
            (los_app["app_id"], los_app["business_name"], los_app["product"], los_app["tenor_months"],
             los_app["requested_amount"], submitted.strftime("%Y-%m-%dT%H:%M:%SZ"),
             sla_due(submitted).strftime("%Y-%m-%dT%H:%M:%SZ"), ASSIGNEE))
        c.executemany(
            "INSERT INTO workflow_step (app_id, step, position, status, note) VALUES (?, ?, ?, ?, ?)",
            [(los_app["app_id"], step, pos, status, note) for pos, (step, status, note) in enumerate(PIPELINE, start=1)])
        # one checklist row per required document, all starting as missing
        c.execute(
            "INSERT INTO application_document (app_doc_id, app_id, doc_type, status, received_count, required_count) "
            "SELECT 'DOC-0421-' || doc_type, ?, doc_type, 'missing', 0, min_count "
            "FROM required_document WHERE product = ?", (los_app["app_id"], los_app["product"]))
        db.add_audit(c, los_app["app_id"], "workflow", "Workflow",
                     "Application registered from the LOS. Checklist created: 6 documents required",
                     event_at=T["register"], graph_version="Graph v0.9")


# ---------------------------------------------------------------- step 2: store and protect
def step2_record_protection(file_count, tokens_masked):
    """The files are stored and tokenised outside copilot.db. Record that it happened."""
    with db.write() as c:
        c.execute("INSERT INTO guardrail_event (app_id, kind, blocked, detail, at) VALUES (?, 'pii_masking', 0, ?, ?)",
                  (APP, f"{file_count} files tokenised: {tokens_masked} identifiers replaced", T["protect"]))
        db.add_audit(c, APP, "guardrail", "Guardrail",
                     f"{file_count} files stored. PII masked before any model call. Injection scan on file text: clean",
                     event_at=T["protect"], ruleset_version="Guardrails v5",
                     pii_tokens_masked=tokens_masked, injection_scan="clean")


# ---------------------------------------------------------------- step 3: read and classify
def step3_classify(files, uploaded_at, ocr_pages, classify_cost, at):
    """Attach each classified file to its checklist row and update the counts."""
    with db.write() as c:
        for f in files:
            row = db.one_row(c, "SELECT app_doc_id FROM application_document WHERE app_id = ? AND doc_type = ?",
                             (APP, f["doc_type"]))
            c.execute(
                "INSERT INTO document_file (file_id, app_doc_id, storage_uri, page_count, readability, "
                "detected_type, type_confidence, uploaded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (f["file_id"], row["app_doc_id"], f"tokenised://synthetic/0421/{f['doc_type']}.pdf", f["pages"],
                 f["readability"], f["doc_type"], f["confidence"], uploaded_at))
            c.execute("UPDATE application_document SET status = 'received', received_count = ?, finding_note = ? "
                      "WHERE app_doc_id = ?", (f["count"], f["note"], row["app_doc_id"]))
        c.executemany("INSERT INTO cost_record (app_id, step, ocr_pages, cost_inr, recorded_at) VALUES (?, ?, ?, ?, ?)",
                      [(APP, "document reading (OCR)", ocr_pages, round(ocr_pages * 0.2), at),
                       (APP, "file classification (LLM)", None, classify_cost, at)])
        db.add_audit(c, APP, "agent", "Intake agent",
                     f"Classified {len(files)} file(s): " + ", ".join(f["doc_type"] for f in files),
                     event_at=at, prompt_version="intake v1.2")


# ---------------------------------------------------------------- step 4: completeness check
def step4_completeness(at):
    """Compare what arrived with the checklist. Gaps: write them and a draft request, then the workflow pauses.
    No gaps: clear any old gap and let the workflow continue. Returns True when the file is complete."""
    with db.write() as c:
        docs = db.all_rows(
            c, "SELECT a.app_doc_id, a.received_count, a.required_count, r.display_name "
               "FROM application_document a JOIN required_document r "
               "ON r.doc_type = a.doc_type AND r.product = 'working_capital_loan' "
               "WHERE a.app_id = ?", (APP,))
        gaps = [d for d in docs if d["received_count"] < d["required_count"]]
        # always recompute the gaps from the current state
        c.execute("DELETE FROM finding WHERE app_id = ? AND kind = 'missing_doc'", (APP,))
        if not gaps:
            c.execute("UPDATE applicant_request SET status = 'sent' "
                      "WHERE app_id = ? AND status IN ('draft', 'edited', 'handed_to_rm')", (APP,))
            c.execute("UPDATE application SET stage = 'document_check' WHERE app_id = ?", (APP,))
            c.execute("UPDATE workflow_step SET status = 'done', note = '6 files classified' "
                      "WHERE app_id = ? AND step = 'intake'", (APP,))
            c.execute("UPDATE workflow_step SET status = 'current', note = 'Extracting' "
                      "WHERE app_id = ? AND step = 'documents'", (APP,))
            db.add_audit(c, APP, "rules", "Rules engine", "Checklist for working-capital loan: complete",
                         event_at=at, ruleset_version="Ruleset 2026-10")
            return True
        items = []
        for d in gaps:
            note = "None uploaded" if d["received_count"] == 0 else f"{d['received_count']} of {d['required_count']}"
            items.append(f"{d['display_name']} ({d['received_count']} of {d['required_count']} received)")
            c.execute("UPDATE application_document SET finding_note = ? WHERE app_doc_id = ?", (note, d["app_doc_id"]))
            c.execute("INSERT INTO finding (finding_id, app_id, kind, check_name, result, severity, detail, created_at) "
                      "VALUES (?, ?, 'missing_doc', ?, 'deviation', 'high', ?, ?)",
                      (f"FND-0421-{d['app_doc_id'][9:]}", APP, f"{d['display_name']}: missing", note, at))
        body = ("Dear Sundaram Textiles team,\n\n"
                "Thank you for applying for a working-capital loan. To continue we still need:\n\n"
                + "\n".join(f"{i}. {t}" for i, t in enumerate(items, start=1))
                + "\n\nPlease upload these in the applicant portal. This message is about documents only. "
                  "It is not a credit decision.\n\nNorthbridge Bank SME Lending")
        c.execute("INSERT INTO applicant_request (request_id, app_id, subject, body, missing_items, status, created_at) "
                  "VALUES ('REQ-0421-1', ?, ?, ?, ?, 'draft', ?)",
                  (APP, f"Documents needed to continue your loan application {APP}", body, json.dumps(items), at))
        c.execute("UPDATE application SET stage = 'documents_missing' WHERE app_id = ?", (APP,))
        c.execute("UPDATE workflow_step SET status = 'current', note = ? WHERE app_id = ? AND step = 'intake'",
                  (f"{len(gaps)} document(s) missing", APP))
        db.add_audit(c, APP, "rules", "Rules engine", "Checklist incomplete: " + "; ".join(items),
                     event_at=at, ruleset_version="Ruleset 2026-10")
        db.add_audit(c, APP, "workflow", "Workflow", "Paused: waiting for documents",
                     event_at=at, graph_version="Graph v0.9")
        return False


# ---------------------------------------------------------------- step 5: extract and calculate
def step5_save_extraction():
    """Save what the extraction step read from the documents. The LLM reads; it does no arithmetic."""
    with db.write() as c:
        fields = "(file_id, field_name, value_num, period, confidence, source)"
        c.executemany(f"INSERT INTO extracted_field {fields} VALUES (?, ?, ?, ?, 0.97, 'ocr_llm')",
                      [(BANK, "monthly_credits", v, p) for p, v in zip(MONTHS, CREDITS)]
                      + [(BANK, "month_end_balance", v, p) for p, v in zip(MONTHS, BALANCES)])
        c.executemany(f"INSERT INTO extracted_field {fields} VALUES (?, ?, ?, ?, 0.96, 'ocr_llm')",
                      [(GSTF, "gst_taxable_outward", v, p) for p, v in zip(MONTHS, GST_TURNOVER)]
                      + [(GSTF, "gst_filing_delay_days", v, p) for p, v in zip(MONTHS, GST_DELAY_DAYS)])
        # one row per returned cheque found in the narrations, with its page
        c.execute("INSERT INTO extracted_field (file_id, field_name, value_num, value_text, period, "
                  "page_no, confidence, source) VALUES (?, 'cheque_return_event', 1, "
                  "'CHQ RTN INSUFFICIENT FUNDS', '2026-06', 22, 0.95, 'ocr_llm')", (BANK,))
        c.execute("INSERT INTO extracted_field (file_id, field_name, value_num, period, page_no, "
                  "confidence, source) VALUES (?, 'itr_gross_receipts', 28500000, 'FY2024-25', 3, "
                  "0.94, 'ocr_llm')", (ITRF,))
        c.execute("INSERT INTO extracted_field (file_id, field_name, value_num, page_no, confidence, source) "
                  "VALUES (?, 'total_credits_printed', 27600000, 36, 0.98, 'ocr_llm')", (BANK,))


def step5_calculate(at):
    """Calculate in Python from the saved fields, check the totals, and save the derived metrics.
    Do the arithmetic here, not in SQL: SQLite divides whole numbers as whole numbers (29 / 100 gives 0)."""
    with db.write() as c:
        def series(file_id, field):
            rows = db.all_rows(c, "SELECT value_num FROM extracted_field "
                                  "WHERE file_id = ? AND field_name = ? ORDER BY period", (file_id, field))
            return [r["value_num"] for r in rows]

        credits, balances = series(BANK, "monthly_credits"), series(BANK, "month_end_balance")
        gst, delays = series(GSTF, "gst_taxable_outward"), series(GSTF, "gst_filing_delay_days")
        printed = series(BANK, "total_credits_printed")[0]
        # validation: the printed total must match the total recomputed from the months
        c.execute("INSERT INTO extracted_field (file_id, field_name, value_num, confidence, source) "
                  "VALUES (?, 'total_credits_recomputed', ?, 1.0, 'recomputed')", (BANK, sum(credits)))
        if sum(credits) != printed:
            raise ValueError("Statement total does not match its months: send to the underwriter")
        returns = db.all_rows(c, "SELECT 1 FROM extracted_field "
                                 "WHERE file_id = ? AND field_name = 'cheque_return_event'", (BANK,))
        metrics = [
            ("annual_bank_credits", sum(credits), "INR"),
            ("avg_balance_12m", sum(balances) / len(balances), "INR"),
            ("cheque_returns_12m", len(returns), "count"),
            ("gst_turnover_12m", sum(gst), "INR"),
            ("max_gst_filing_delay_days", max(delays), "days"),
            # variance as a share of GST turnover
            ("turnover_variance_pct", round(abs(sum(gst) - sum(credits)) / sum(gst) * 100, 2), "%"),
        ]
        c.executemany("INSERT INTO derived_metric (app_id, metric, value, unit, formula_version, computed_at) "
                      "VALUES (?, ?, ?, ?, 'v1', ?)", [(APP, name, value, unit, at) for name, value, unit in metrics])
        notes = {"DOC-0421-bank_statement": ("Credits ₹2.76 cr, average balance ₹4.1 L, 1 returned cheque", 0),
                 "DOC-0421-gst_return": ("Turnover ₹2.90 cr, 1 return filed 35 days late", 1),
                 "DOC-0421-itr": ("Gross receipts ₹2.85 cr, consistent with GST within 2%", 0)}
        c.executemany("UPDATE application_document SET finding_note = ?, attention = ? WHERE app_doc_id = ?",
                      [(note, flag, doc) for doc, (note, flag) in notes.items()])
        c.execute("UPDATE workflow_step SET status = 'done', note = 'Extracted and cross-checked' "
                  "WHERE app_id = ? AND step = 'documents'", (APP,))
        c.execute("UPDATE workflow_step SET status = 'current', note = 'Policy check running' "
                  "WHERE app_id = ? AND step = 'policy'", (APP,))
        c.execute("UPDATE application SET stage = 'policy_check' WHERE app_id = ?", (APP,))
        c.execute("INSERT INTO cost_record (app_id, step, tokens_in, tokens_out, cost_inr, recorded_at) "
                  "VALUES (?, 'document extraction (LLM)', 52000, 4200, 38, ?)", (APP, at))
        db.add_audit(c, APP, "agent", "Document agent",
                     "Extracted turnover, balances and cheque returns. Totals recomputed in code",
                     event_at=at, prompt_version="docs v1.3")
        db.add_audit(c, APP, "rules", "Rules engine", "Cross-check: turnover variance 4.83%, inside the 10% tolerance",
                     event_at=at, ruleset_version="Ruleset 2026-10")


# ---------------------------------------------------------------- step 6: context lookups
def step6_context(bureau, core, at):
    """bureau and core are the answers from the bureau and core banking APIs. Keep the values the scorecard needs."""
    with db.write() as c:
        c.executemany("INSERT INTO derived_metric (app_id, metric, value, unit, formula_version, computed_at) "
                      "VALUES (?, ?, ?, ?, ?, ?)",
                      [(APP, "bureau_score", bureau["bureau_score"], "score", "source: bureau API", at),
                       (APP, "business_vintage_years", core["relationship_years"], "years", "source: core banking API", at)])
        c.execute("UPDATE application_document SET finding_note = 'Verified against core banking' WHERE app_doc_id = 'DOC-0421-kyc'")
        db.add_audit(c, APP, "tool", "Bureau lookup", f"Bureau score {bureau['bureau_score']}, no delinquencies in 12 months", event_at=at)
        db.add_audit(c, APP, "tool", "Core banking lookup",
                     f"{len(core['accounts'])} account, relationship {core['relationship_years']} years, KYC verified", event_at=at)


# ---------------------------------------------------------------- step 7: policy check
def step7a_findings(at):
    """The rules engine: one finding per check, worked out from the derived metrics."""
    with db.write() as c:
        app = db.one_row(c, "SELECT requested_amount FROM application WHERE app_id = ?", (APP,))
        m = {r["metric"]: r["value"] for r in db.all_rows(c, "SELECT metric, value FROM derived_metric WHERE app_id = ?", (APP,))}
        m["exposure_pct"] = round(app["requested_amount"] / m["annual_bank_credits"] * 100, 2)
        for key, rule_id, check, metric, unit, threshold, result_of, detail in RULES:
            value = m[metric]
            c.execute(
                "INSERT INTO finding (finding_id, app_id, kind, rule_id, check_name, result, severity, computed_value, "
                "threshold, unit, detail, ruleset_version, created_at) "
                "VALUES (?, ?, 'policy_check', ?, ?, ?, 'info', ?, ?, ?, ?, 'Ruleset 2026-10', ?)",
                (f"FND-0421-{key}", APP, rule_id, check, result_of(value), value, threshold, unit,
                 detail.format(value if unit != "days" else int(value)), at))


def step7b_save_hits(at):
    """Save every clause Chroma returned, with its wording, before the LLM decides which ones apply."""
    with db.write() as c:
        c.executemany(
            "INSERT INTO retrieved_chunk (app_id, rank, score, used, chroma_chunk_id, doc_id, clause_no, policy_version, "
            "section_path, page_no, chunk_text, query_text) VALUES (?, ?, ?, 0, ?, 'CREDIT_POLICY', ?, 'v7.2', ?, ?, ?, ?)",
            [(APP, rank, score, f"CREDIT_POLICY:v7.2:{clause}", clause, CLAUSES[clause][0], CLAUSES[clause][1], CLAUSES[clause][2],
              "Check eligibility, exposure, cheque returns, turnover and GST filing") for rank, score, clause in HITS])


def step7c_attach(matches, at):
    """matches: {finding key: clause number}, as chosen by the policy agent. Code checks each clause was really retrieved."""
    with db.write() as c:
        for key, clause in matches.items():
            chunk = db.one_row(c, "SELECT retrieval_id, chunk_text, policy_version FROM retrieved_chunk WHERE app_id = ? AND clause_no = ?",
                               (APP, clause))
            if chunk is None:                      # in the real flow: leave the finding for the underwriter instead of failing
                raise ValueError(f"Clause {clause} was not retrieved: cannot cite it")
            c.execute("UPDATE finding SET clause_no = ?, policy_version = ?, policy_text = ? WHERE finding_id = ?",
                      (clause, chunk["policy_version"], chunk["chunk_text"], f"FND-0421-{key}"))
            c.execute("UPDATE retrieved_chunk SET used = 1, finding_id = ? WHERE retrieval_id = ?", (f"FND-0421-{key}", chunk["retrieval_id"]))
        c.execute("INSERT INTO guardrail_event (app_id, kind, blocked, detail, at) "
                  "VALUES (?, 'prompt_injection', 0, 'Injection scan on retrieved clauses: clean', ?)", (APP, at))
        c.execute("INSERT INTO cost_record (app_id, step, tokens_in, tokens_out, cost_inr, recorded_at) "
                  "VALUES (?, 'policy check', 12000, 1400, 10, ?)", (APP, at))
        c.execute("UPDATE workflow_step SET status = 'done', note = ? WHERE app_id = ? AND step = 'policy'",
                  (f"{len(matches)} rules checked", APP))
        c.execute("UPDATE workflow_step SET status = 'current', note = 'Scorecard requested' WHERE app_id = ? AND step = 'risk'", (APP,))
        c.execute("UPDATE application SET stage = 'risk_scoring' WHERE app_id = ?", (APP,))
        db.add_audit(c, APP, "agent", "Policy agent",
                     f"Retrieved {len(HITS)} clauses, {len(matches)} of {len(matches)} findings cite a valid clause id",
                     event_at=at, prompt_version="policy v1.1", policy_index_version="Index v7.2")


# ---------------------------------------------------------------- step 8: risk score
def step8_inputs():
    """Build the scorecard request from saved values. Only these fields are sent: no names, no PIN code."""
    with db.read() as c:
        app = db.one_row(c, "SELECT requested_amount FROM application WHERE app_id = ?", (APP,))
        m = {r["metric"]: r["value"] for r in db.all_rows(c, "SELECT metric, value FROM derived_metric WHERE app_id = ?", (APP,))}
    return {"app_id": APP, "customer_id": CUSTOMER,
            "features": {**{name: m[name] for name in SCORE_INPUTS}, "requested_amount": app["requested_amount"]}}


def step8_save(response, at):
    """response is the scorecard's answer. Save it exactly as returned: the LLM never touches the score."""
    with db.write() as c:
        c.execute("INSERT INTO risk_result (app_id, score, band, scorecard_version, reason_codes, status, called_at) "
                  "VALUES (?, ?, ?, ?, ?, 'ok', ?)",
                  (APP, response["score"], response["band"], response["scorecard_version"], json.dumps(response["reason_codes"]), at))
        c.execute("UPDATE workflow_step SET status = 'done', note = 'Scorecard returned' WHERE app_id = ? AND step = 'risk'", (APP,))
        c.execute("UPDATE workflow_step SET status = 'current', note = 'Drafting' WHERE app_id = ? AND step = 'memo'", (APP,))
        c.execute("UPDATE application SET stage = 'memo_drafting' WHERE app_id = ?", (APP,))
        db.add_audit(c, APP, "tool", "Risk tool",
                     f"{response['scorecard_version']} returned {response['score']} ({response['band']}). LLM did not touch the score",
                     event_at=at, scorecard_version=response["scorecard_version"])


# ---------------------------------------------------------------- step 9: memo and fair-lending check
def step9_save_memo(claims, seconds, at):
    """claims: (section, text, clause number, evidence label, finding key) for each sentence of the memo."""
    with db.write() as c:
        c.execute("INSERT INTO memo (memo_id, app_id, version, status, prompt_version, model_name, generation_seconds, ai_disclosure, created_at) "
                  "VALUES ('MEMO-0421-1', ?, 1, 'draft', 'memo v1.4', 'gpt-4.1-mini (synthetic run)', ?, 1, ?)", (APP, seconds, at))
        position = {}
        for section, text, clause, label, finding_key in claims:
            position[section] = position.get(section, 0) + 1
            c.execute("INSERT INTO memo_claim (memo_id, section, position, claim_text, clause_no, policy_version, evidence_label, finding_id) "
                      "VALUES ('MEMO-0421-1', ?, ?, ?, ?, ?, ?, ?)",
                      (section, position[section], text, clause, "v7.2" if clause else None, label,
                       f"FND-0421-{finding_key}" if finding_key else None))
        # the fair-lending check ran on the draft before it was saved
        c.execute("INSERT INTO fairness_check (memo_id, protected_attrs_in_input, proxy_fields_excluded, reasons_mapped, reasons_total, "
                  "lint_passed, regenerations, checked_at) VALUES ('MEMO-0421-1', 0, 1, 5, 5, 1, 0, ?)", (at,))
        c.execute("INSERT INTO guardrail_event (app_id, kind, blocked, detail, at) VALUES (?, 'fair_lending_lint', 0, 'Memo scan passed with no redraft', ?)",
                  (APP, at))
        c.executemany("INSERT INTO cost_record (app_id, step, tokens_in, tokens_out, cost_inr, recorded_at) VALUES (?, ?, ?, ?, ?, ?)",
                      [(APP, "credit memo", 16000, 2600, 27, at), (APP, "compute and storage", None, None, 5, at)])
        c.execute("UPDATE workflow_step SET status = 'done', note = ? WHERE app_id = ? AND step = 'memo'",
                  (f"Drafted in {seconds // 60} min {seconds % 60} s", APP))
        c.execute("UPDATE workflow_step SET status = 'current', note = 'Approve, send back or reject' WHERE app_id = ? AND step = 'decision'", (APP,))
        c.execute("UPDATE application SET stage = 'awaiting_decision' WHERE app_id = ?", (APP,))
        db.add_audit(c, APP, "agent", "Credit memo agent", "Draft produced. Fair-lending lint passed", event_at=at, prompt_version="memo v1.4")
        db.add_audit(c, APP, "workflow", "Workflow", "Paused at human gate. Waiting for underwriter", event_at=at, graph_version="Graph v0.9")


# ---------------------------------------------------------------- variation: the scorecard is unavailable
def variation_scorecard_down(at):
    """The scorecard did not answer after 3 attempts. Note it, mark the score pending, and let the case continue."""
    with db.write() as c:
        c.execute("INSERT INTO dependency_health (service, p95_ms, status, message, at) VALUES ('scorecard', 5000, 'down', ?, ?)",
                  ("Scorecard API timed out after 3 attempts", at))
        c.execute("INSERT INTO risk_result (app_id, score, band, scorecard_version, reason_codes, status, called_at) "
                  "VALUES (?, NULL, NULL, 'Scorecard v3.2', NULL, 'pending', ?)", (APP, at))
        db.add_audit(c, APP, "tool", "Risk tool", "Scorecard not reached after 3 attempts. Score pending; the underwriter is told",
                     event_at=at)


def variation_scorecard_recovered(response, at):
    """Later the scorecard answers: complete the same row instead of adding a new one."""
    with db.write() as c:
        c.execute("UPDATE risk_result SET score = ?, band = ?, reason_codes = ?, status = 'ok', called_at = ? WHERE app_id = ?",
                  (response["score"], response["band"], json.dumps(response["reason_codes"]), at, APP))
        db.add_audit(c, APP, "tool", "Risk tool", f"Scorecard answered later: {response['score']} ({response['band']})", event_at=at,
                     scorecard_version=response["scorecard_version"])


MEMO_CLAIMS = [
    ("summary", "Sundaram Textiles Pvt Ltd requests a 12-month working-capital loan of ₹22,00,000.", None, None, None),
    ("summary", "Annual turnover per GST returns is ₹2.90 crore.", None, "GSTR-3B, 12 months", None),
    ("summary", "The requested amount is 8.0% of bank-verified annual credits (₹2.76 crore), within the exposure limit.",
     "4.3.1", "Bank stmt, 12 months", "EXPOSURE"),
    ("strengths", "Business vintage of 8.6 years meets the minimum of 2 years.", "3.1.2", None, "VINTAGE"),
    ("strengths", "Bureau score of 735 with no delinquencies in the last 12 months.", None, "Bureau report 23 Nov", None),
    ("strengths", "Average month-end balance of ₹4.1 lakh over 12 months.", None, "Bank stmt, 12 months", None),
    ("strengths", "GST turnover and bank credits differ by only 4.8%, inside the 10% tolerance.", "6.1.1", None, "TURNOVER"),
    ("risks", "1 cheque return in 12 months, within the guideline of 2.", "5.2.4", "Bank stmt p.22", "CHEQUE"),
    ("risks", "One GST return (January 2026) was filed 35 days late.", "6.2.3", "GSTR-3B, Jan 2026", "GST"),
    ("deviations", "No policy deviations. The late GST filing is noted, as the policy requires.", "6.2.3", None, "GST"),
    ("recommendation", "Approve as requested, subject to your review. Risk band is Low.", None, "Scorecard v3.2", None),
]
MATCHES = {"VINTAGE": "3.1.2", "EXPOSURE": "4.3.1", "CHEQUE": "5.2.4", "TURNOVER": "6.1.1", "GST": "6.2.3"}
BUREAU = {"customer_id": CUSTOMER, "bureau_score": 735, "report_date": "2026-11-23", "active_loans": 1, "enquiries_last_6m": 1,
          "delinquencies_last_12m": 0, "max_days_past_due_12m": 0}
CORE = {"customer_id": CUSTOMER, "business_name": "Sundaram Textiles Pvt Ltd", "relationship_since": "2018-04-09", "relationship_years": 8.6,
        "accounts": [{"account_token": "ACCT-TOK-0421-01", "account_type": "current", "opened_date": "2018-04-09", "status": "active",
                      "current_balance": 398000, "avg_balance_6m": 405000, "avg_balance_12m": 410000}]}


# ---------------------------------------------------------------- run the workflow side on a throwaway database
if __name__ == "__main__":
    import tempfile
    from app import config

    config.DB_PATH = Path(tempfile.mkdtemp()) / "example.db"
    conn = db.connect()
    db.init_schema(conn)
    conn.close()
    load_reference_data()
    step1_register(LOS_APPLICATION)
    step2_record_protection(5, 148)
    step3_classify(BATCH_1, "2026-11-23T09:12:40Z", 71, 3, T["classify"])
    print("complete after first upload?", step4_completeness(T["gap"]))
    step3_classify(BATCH_2, "2026-11-24T10:05:00Z", 8, 1, T["resume"])
    print("complete after second upload?", step4_completeness(T["complete"]))
    step5_save_extraction()
    step5_calculate(T["extract"])
    step6_context(BUREAU, CORE, T["context"])
    step7a_findings(T["policy"])
    step7b_save_hits(T["policy"])
    step7c_attach(MATCHES, T["attach"])
    print("scorecard request:", json.dumps(step8_inputs()["features"]))
    print("(the scorecard call is made here; step8_save(response, ...) stores its answer)")
    with db.read() as c:
        print(db.one_row(c, "SELECT * FROM v_work_queue WHERE app_id = ?", (APP,)))
