"""Deterministic metrics over a loan dossier (bank statements, GSTR-3B, ITR, KYC).

Inputs are StoredDocument.fields (R3's code extractor) and the masked text. Every number the agents,
rules and scorecard use is computed here; the LLM never computes or edits one.
"""
from __future__ import annotations

import re
import sys
from datetime import date
from pathlib import Path
from statistics import mean

from loan_agents.common.models import StoredDocument
from loan_agents.extraction.util import parse_date, pct

RETURN_RE = re.compile(r"\b(cheque|chq|ecs|nach|inward|outward)\b.*\b(return(ed)?|bounce[ds]?|dishono(u)?red|unpaid)\b"
                       r"|\b(return(ed)?|bounce[ds]?|dishono(u)?red)\b.*\b(cheque|chq|ecs|nach)\b", re.I)
QUARTER_DUE = {"Q1": (0, 7), "Q2": (0, 10), "Q3": (1, 1), "Q4": (1, 4)}   # (years after FY start, month)


def _val(doc: StoredDocument, name: str):
    f = doc.fields.get(name) or {}
    return f.get("normalized_value", f.get("value"))


def month_of(doc: StoredDocument) -> str | None:
    start = _val(doc, "statement_start_date")
    if start and (m := re.match(r"\d{2}-(\d{2})-(\d{4})", str(start))):
        return f"{m.group(2)}-{m.group(1)}"
    m = re.search(r"_(\d{4}-\d{2})\.\w+$", doc.filename)
    return m.group(1) if m else None


def quarter_of(doc: StoredDocument) -> str | None:
    m = re.search(r"FY\d{4}-\d{2}-Q[1-4]", str(_val(doc, "tax_period") or doc.filename), re.I)
    return m.group(0).upper() if m else None


def ay_of(doc: StoredDocument) -> str | None:
    m = re.search(r"AY\d{4}-\d{2}", str(_val(doc, "assessment_year") or doc.filename))
    return m.group(0) if m else None


def _ym(s: str) -> int:
    y, m = s.split("-")
    return int(y) * 12 + int(m)


def longest_run(months: list[str]) -> list[str]:
    """Longest run of consecutive calendar months."""
    ms = sorted(set(months), key=_ym)
    best, cur = [], []
    for m in ms:
        cur = cur + [m] if cur and _ym(m) - _ym(cur[-1]) == 1 else [m]
        best = cur if len(cur) > len(best) else best
    return best


def gst_filing_delay(doc: StoredDocument, due_day: int) -> int | None:
    q = quarter_of(doc)
    m = re.search(r"Date of filing:\s*(\d{2}-\w{3}-\d{4})", str(_val(doc, "tax_period") or "") + "\n" + doc.text)
    if not q or not m:
        return None
    filed = parse_date(m.group(1))
    fy_start = int(q[2:6])
    add_years, month = QUARTER_DUE[q[-2:]]
    due = date(fy_start + add_years, month, due_day)
    return max(0, (filed - due).days) if filed else None


def r3_validation(docs: list[StoredDocument]) -> list[dict]:
    """R3's cross-document validators (GSTIN / name / address / dates / balance chain / periods)."""
    root = Path(__file__).resolve().parents[3] / "services" / "policy_rag"
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from policy_rag.ingestion.validate import validate_application
    records = [{"document_type": d.extractor_doc_type or "unknown", "fields": d.fields, "source_file": d.filename}
               for d in docs if d.fields]
    return validate_application(records, [])


def compute(by_type: dict[str, list[StoredDocument]], all_docs: list[StoredDocument], constants: dict,
            today: date) -> tuple[dict, dict, list[dict]]:
    """Returns (metrics, evidence {metric: [doc_id]}, r3 issues)."""
    m: dict = {}
    ev: dict[str, list[str]] = {}

    # ---- bank statements
    stm = [(month_of(d), d) for d in by_type.get("bank_statement", [])]
    stm = sorted([(k, d) for k, d in stm if k], key=lambda p: _ym(p[0]))
    if stm:
        run = set(longest_run([k for k, _ in stm]))
        credits = {k: float(_val(d, "transaction_credits_total_inr") or 0) for k, d in stm}
        closes = [float(_val(d, "closing_balance_inr")) for _, d in stm if _val(d, "closing_balance_inr") is not None]
        m["bank_months_covered"] = len(run)
        m["bank_credits_total"] = round(sum(credits.values()), 2)
        m["avg_monthly_credits"] = round(m["bank_credits_total"] / len(credits), 2)
        m["annual_bank_credits"] = round(m["avg_monthly_credits"] * 12, 0)
        if closes:
            m["avg_closing_balance"] = round(mean(closes), 2)
            m["min_closing_balance"] = round(min(closes), 2)
        lines = [ln for _, d in stm for ln in d.text.splitlines()]
        m["cheque_returns"] = sum(1 for ln in lines if RETURN_RE.search(ln) and "gst" not in ln.lower())
        m["emi_debits"] = sum(1 for ln in lines if re.search(r"\bemi\b", ln, re.I))
        ev |= {k: [d.doc_id for _, d in stm] for k in ("bank_credits_total", "annual_bank_credits",
                                                         "avg_closing_balance", "cheque_returns", "bank_months_covered")}

    # ---- GST returns (latest financial year present)
    gst = [(quarter_of(d), d) for d in by_type.get("gst_return", [])]
    gst = [(q, d) for q, d in gst if q]
    if gst:
        fy = max(q[:9] for q, _ in gst)
        cur = {q: d for q, d in gst if q.startswith(fy)}
        tv = {q: float(_val(d, "reported_turnover_inr") or 0) for q, d in cur.items()}
        m["gst_quarters_filed"] = len(cur)
        m["gst_turnover_fy"] = round(sum(tv.values()), 2)
        m["gst_q4_turnover"] = tv.get(f"{fy}-Q4")
        delays = [x for d in cur.values() if (x := gst_filing_delay(d, constants["gst_due_day"])) is not None]
        m["max_gst_filing_delay_days"] = max(delays) if delays else None
        ev |= {k: [d.doc_id for d in cur.values()] for k in ("gst_turnover_fy", "gst_quarters_filed",
                                                             "max_gst_filing_delay_days")}
        # GST Q4 (Jan-Mar) vs bank credits Jan-Mar, GST grossed up because bank credits include tax
        q4m = [f"{int(fy[2:6]) + 1}-0{i}" for i in (1, 2, 3)]
        if stm and m.get("gst_q4_turnover") and all(k in credits for k in q4m):
            bank_q4 = sum(credits[k] for k in q4m)
            m["gst_vs_bank_q4_pct"] = pct(m["gst_q4_turnover"] * (1 + constants["gst_rate_gross_up"]), bank_q4)
            ev["gst_vs_bank_q4_pct"] = [d.doc_id for k, d in stm if k in q4m] + [cur[f"{fy}-Q4"].doc_id]

    # ---- ITR
    itr = {ay_of(d): d for d in by_type.get("itr", []) if ay_of(d)}
    if itr:
        m["itr_turnover_ay"] = {a: float(_val(d, "gross_turnover_inr")) for a, d in itr.items()
                                if _val(d, "gross_turnover_inr") is not None}
        m["itr_net_profit_ay"] = {a: float(_val(d, "net_profit_before_tax_inr")) for a, d in itr.items()
                                  if _val(d, "net_profit_before_tax_inr") is not None}
        ays = sorted(m["itr_turnover_ay"])
        if ays:
            latest = ays[-1]
            m["itr_turnover_latest"] = m["itr_turnover_ay"][latest]
            if latest in m["itr_net_profit_ay"] and m["itr_turnover_latest"]:
                m["net_profit_margin_pct"] = round(m["itr_net_profit_ay"][latest] / m["itr_turnover_latest"] * 100, 2)
            if len(ays) > 1:
                m["turnover_growth_pct"] = pct(m["itr_turnover_ay"][ays[-1]], m["itr_turnover_ay"][ays[-2]])
            if m.get("gst_turnover_fy") and m.get("gst_quarters_filed") == 4:
                m["itr_vs_gst_pct"] = pct(m["itr_turnover_latest"], m["gst_turnover_fy"])
            ev["itr_turnover_latest"] = [itr[latest].doc_id]

    # ---- vintage (incorporation / registration of the entity)
    dates = []
    for t in ("incorporation_certificate", "llp_certificate", "partnership_deed"):
        for d in by_type.get(t, []):
            v = parse_date(str(_val(d, "incorporation_date") or "").strip())
            if not v and (mm := re.search(r"_(\d{4}-\d{2}-\d{2})\.\w+$", d.filename)):
                v = date.fromisoformat(mm.group(1))
            if v:
                dates.append((v, d.doc_id))
    if dates:
        v, did = min(dates)
        m["vintage_years"] = round((today - v).days / 365.25, 1)
        ev["vintage_years"] = [did]

    # ---- cross-document consistency (R3 validators)
    issues = r3_validation(all_docs)
    codes = {i["code"] for i in issues}
    if all_docs:
        m["identity_consistent"] = not ({"GSTIN_MISMATCH", "NAME_MISMATCH"} & codes)
        m["address_consistent"] = "ADDRESS_MISMATCH" not in codes
        m["registration_dates_consistent"] = "REGISTRATION_DATE_CONFLICT" not in codes
    if stm:
        m["balance_continuity_ok"] = not ({"BALANCE_RECONCILIATION", "OPENING_CLOSING_BALANCE_GAP",
                                           "STATEMENT_DATE_CONFLICT"} & codes)
    return m, ev, issues
