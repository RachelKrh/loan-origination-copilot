"""Build the demo data around the 50 supplied loan applications (all synthetic).

Reads every dossier in data/applications/<folder>/documents with R3's deterministic extractor and writes:
  1. services/mock_services/app/seed.json   customers, KYC, bureau, core banking accounts and LOS applications
  2. data/applications/index.json           LN-2026-xxxx -> document folder, customer id, scenario
  3. data/demo_uploads/<app_id>/            the documents an applicant "re-uploads" for the 3 incomplete files

What comes from the documents: business name, constitution, balances (core banking averages), turnover.
What is synthetic seed data (the LOS/bureau/core banking do not exist in the dossiers): requested amount,
bureau history, relationship start date, KYC status. Scenario overrides are listed in SCENARIOS so the
panel can see exactly which inputs were planted.

    uv run python scripts/build_demo_data.py
"""
from __future__ import annotations

import json
import random
import re
import sys
from datetime import date
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "policy_rag"))

from policy_rag.ingestion.classify import classify_document  # noqa: E402
from policy_rag.ingestion.extract_fields import extract_document_fields  # noqa: E402
from policy_rag.ingestion.pdf_extract import extract_pdf_pages  # noqa: E402

APPS = ROOT / "data" / "applications"
SEED = ROOT / "services" / "mock_services" / "app" / "seed.json"
INDEX = APPS / "index.json"
UPLOADS = ROOT / "data" / "demo_uploads"
CAP = 5_000_000

# Planted scenarios (seed data only; the documents are never edited). Folder -> overrides.
SCENARIOS = {
    "Kavery_Enterprises": {"scenario": "Happy path: clean partnership file"},
    "Nilgiri_Tea_Exports_LLP": {"scenario": "Happy path: clean LLP file"},
    "Thar_Jewellers_Private_Limited": {"scenario": "Reject: requested INR 65 lakh is above the INR 50 lakh product cap",
                                       "requested_amount": 6_500_000},
    "Lonavala_Resorts_LLP": {"scenario": "Reject: bureau score 642 and 95 days past due in the last 12 months",
                             "bureau": {"bureau_score": 642, "max_days_past_due_12m": 95, "delinquencies_last_12m": 3,
                                        "enquiries_last_6m": 5}},
    "Ravi_Bakery_Private_Limited": {"scenario": "Refer: bureau score 684 is below the 700 referral threshold",
                                    "bureau": {"bureau_score": 684, "enquiries_last_6m": 3}},
    "Doon_Hardware_Private_Limited": {"scenario": "Refer: KYC re-verification pending in core banking",
                                      "kyc": {"status": "re_kyc_due", "last_verified": "2023-04-11"}},
}
# The answer key's 10 flawed files keep ordinary seed data so the document problem is the only issue.


def _money(s: str) -> float:
    return float(s.replace(",", ""))


def read_dossier(folder: Path) -> dict:
    out = {"folder": folder.name, "closing": {}, "opening": {}, "itr": {}, "gst_q": {}, "dates": {}}
    for pdf in sorted((folder / "documents").glob("*.pdf")):
        pages, _ = extract_pdf_pages(pdf)
        text = "\n".join(p.text for p in pages)
        dtype = classify_document(pdf, text)
        fields = extract_document_fields(pdf, dtype, pages)
        if dtype == "bank_statement":
            m = re.search(r"_(\d{4}-\d{2})\.pdf$", pdf.name)
            if m and "closing_balance_inr" in fields:
                out["closing"][m.group(1)] = fields["closing_balance_inr"]["normalized_value"]
                out["opening"][m.group(1)] = fields["opening_balance_inr"]["normalized_value"]
                out.setdefault("bank_name", re.search(r"BankStatement_(\w+?)_\d{4}", pdf.name).group(1))
                out.setdefault("ifsc", (fields.get("ifsc") or {}).get("value"))
                out.setdefault("holder", (fields.get("legal_name") or {}).get("value"))
        elif dtype == "itr":
            ay = (fields.get("assessment_year") or {}).get("value")
            if ay and "gross_turnover_inr" in fields:
                out["itr"][ay] = fields["gross_turnover_inr"]["normalized_value"]
        elif dtype == "gst_return":
            per = (fields.get("tax_period") or {}).get("value", "")
            q = re.search(r"FY\d{4}-\d{2}-Q[1-4]", per)
            if q and "reported_turnover_inr" in fields:
                out["gst_q"][q.group(0)] = fields["reported_turnover_inr"]["normalized_value"]
            if "gstin" in fields:
                out.setdefault("gstin", fields["gstin"]["value"])
            if "legal_name" in fields:
                out.setdefault("gst_legal_name", fields["legal_name"]["value"])
        if "KYC" in pdf.name:
            kind = pdf.stem.split("_")[2]
            out["dates"][kind] = pdf.stem.split("_")[-1]
            if kind == "BoardResolution":
                m = re.search(r"facility of INR ([\d,]+\.\d\d)", text)
                if m:
                    out["board_amount"] = _money(m.group(1))
            if kind in ("CertificateOfIncorporation", "LLPIncorporationCertificate", "PartnershipDeed"):
                out["registered_office"] = (fields.get("registered_office") or {}).get("value")
                out["constitution"] = {"CertificateOfIncorporation": "pvt_ltd",
                                       "LLPIncorporationCertificate": "llp",
                                       "PartnershipDeed": "partnership"}[kind]
    if "constitution" not in out:
        n = folder.name.lower()
        out["constitution"] = "llp" if n.endswith("_llp") else "pvt_ltd" if "private_limited" in n else "partnership"
    return out


def requested_amount(d: dict, rng: random.Random) -> int:
    turnover = d["itr"][max(d["itr"])] if d["itr"] else 2e7
    base = min(0.15 * turnover, 0.8 * d.get("board_amount", 1e9), 4_800_000)
    base *= rng.uniform(0.75, 1.0)
    return int(max(1_000_000, base) // 50_000 * 50_000)


def build() -> None:
    rng = random.Random(7)
    folders = sorted(p for p in APPS.iterdir() if p.is_dir())
    customers, applications, index = [], [], {}
    dossiers = {}
    for i, folder in enumerate(folders, 1):
        d = read_dossier(folder)
        dossiers[folder.name] = d
        app_id, cust = f"LN-2026-{i:04d}", f"CUST-{i:04d}"
        sc = SCENARIOS.get(folder.name, {})
        name = d.get("gst_legal_name") or folder.name.replace("_", " ")
        closes = [d["closing"][k] for k in sorted(d["closing"])]
        avg6 = int(mean(closes)) if closes else 500_000
        opened_year = rng.randint(2012, 2021)
        bureau = {"bureau_score": rng.randint(728, 812), "report_date": "2026-11-20",
                  "active_loans": rng.randint(0, 3), "enquiries_last_6m": rng.randint(0, 2),
                  "delinquencies_last_12m": 0, "max_days_past_due_12m": 0} | sc.get("bureau", {})
        customers.append({
            "customer_id": cust, "business_name": name,
            "kyc": sc.get("kyc", {"status": "verified", "last_verified": f"2026-{rng.randint(1, 10):02d}-{rng.randint(1, 28):02d}"}),
            "bureau": bureau,
            "accounts": [{"account_token": f"ACCT-TOK-{i:04d}-01", "account_type": "current",
                          "opened_date": f"{opened_year}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}",
                          "status": "active", "current_balance": int(closes[-1]) if closes else avg6,
                          "avg_balance_6m": avg6, "avg_balance_12m": int(avg6 * rng.uniform(0.92, 1.02))}],
        })
        amount = sc.get("requested_amount") or requested_amount(d, rng)
        applications.append({"app_id": app_id, "customer_id": cust, "business_name": name,
                             "product": "working_capital_loan", "tenor_months": 12, "requested_amount": amount,
                             "stage": "intake",
                             "submitted_at": f"2026-11-2{i % 5}T{9 + i % 8:02d}:{(i * 7) % 60:02d}:00+05:30"})
        index[app_id] = {"folder": folder.name, "customer_id": cust, "business_name": name,
                         "constitution": d["constitution"], "scenario": sc.get("scenario", "")}

    # one more planted scenario, chosen from the data: the smallest turnover gets a limit above 20% of it
    import csv
    flawed = {r["folder"] for r in csv.DictReader((APPS / "data_quality_answer_key.csv").open())}
    clean = [f for f in dossiers if f not in SCENARIOS and f not in flawed and dossiers[f]["itr"]]
    small = min(clean, key=lambda f: dossiers[f]["itr"][max(dossiers[f]["itr"])])
    t = dossiers[small]["itr"][max(dossiers[small]["itr"])]
    over = int(min(4_950_000, 0.2 * t * 1.25) // 50_000 * 50_000)
    for a in applications:
        if index[a["app_id"]]["folder"] == small and over > 0.2 * t:
            a["requested_amount"] = over
            index[a["app_id"]]["scenario"] = (f"Refer: requested INR {over:,} is above the turnover-method limit "
                                              f"(20% of ITR turnover INR {int(t):,})")

    SEED.write_text(json.dumps({"customers": customers, "applications": applications}, indent=1))
    INDEX.write_text(json.dumps(index, indent=1))
    print(f"{len(applications)} applications -> {SEED.relative_to(ROOT)} and {INDEX.relative_to(ROOT)}")
    for k, v in index.items():
        if v["scenario"]:
            print(f"  {k} {v['folder']}: {v['scenario']}")
    by_folder = {v["folder"]: k for k, v in index.items()}
    demo_uploads(dossiers, by_folder)


# --------------------------------------------------------------------------- demo re-uploads
FOOT = "SYNTHETIC TRAINING DATA - NOT A GENUINE DOCUMENT  |  page 1"


def _inr(x: float) -> str:
    """Indian digit grouping: 44,68,169.40"""
    neg, x = x < 0, abs(x)
    whole, frac = f"{x:.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ("-" if neg else "") + ",".join(groups + [tail]) + "." + frac if groups else ("-" if neg else "") + tail + "." + frac


def _pdf(path: Path, lines: list[str], table: list[list[str]] | None = None, after: list[str] | None = None) -> None:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    styles = getSampleStyleSheet()
    story = [Paragraph(FOOT, styles["Normal"]), Spacer(1, 6)]
    story += [Paragraph(l, styles["Normal"]) for l in lines]
    if table:
        t = Table(table, repeatRows=1)
        t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8), ("GRID", (0, 0), (-1, -1), 0.25, colors.grey)]))
        story += [Spacer(1, 6), t]
    story += [Paragraph(l, styles["Normal"]) for l in (after or [])]
    path.parent.mkdir(parents=True, exist_ok=True)
    SimpleDocTemplate(str(path), pagesize=A4).build(story)


def demo_uploads(dossiers: dict, by_folder: dict) -> None:
    rng = random.Random(11)
    # 1. Malabar Traders LLP: the missing March 2026 bank statement (balances chain Feb close -> Apr open)
    m = dossiers["Malabar_Traders_LLP"]
    opening, closing = m["closing"]["2026-02"], m["opening"]["2026-04"]
    rows, bal = [["Date", "Description", "Debit (INR)", "Credit (INR)", "Balance (INR)"]], opening
    plan = [("03-Mar-2026", "NEFT CR - Customer payment ref 310455", +1), ("05-Mar-2026", "Rent - Registered premises", -1),
            ("07-Mar-2026", "Salary and wages", -1), ("12-Mar-2026", "RTGS CR - Client remittance ref 552190", +1),
            ("16-Mar-2026", "NEFT DR - Supplier payment ref 774310", -1), ("20-Mar-2026", "GST challan payment", -1),
            ("24-Mar-2026", "NEFT CR - Customer payment ref 640021", +1)]
    amounts = [rng.uniform(9e5, 1.6e6) if s > 0 else rng.uniform(1.2e5, 9e5) for _, _, s in plan]
    gap = closing - (opening + sum(a * s for a, (_, _, s) in zip(amounts, plan)))
    plan.append(("28-Mar-2026", "NEFT CR - Customer payment ref 902117" if gap >= 0 else "NEFT DR - Supplier payment ref 902117",
                 1 if gap >= 0 else -1))
    amounts.append(abs(gap))
    for (dt, desc, s), a in zip(plan, amounts):
        a = round(a, 2)
        bal = round(bal + s * a, 2)
        rows.append([dt, desc, _inr(a) if s < 0 else "", _inr(a) if s > 0 else "", _inr(bal)])
    bal = closing  # absorb rounding
    rows[-1][-1] = _inr(closing)
    _pdf(UPLOADS / by_folder["Malabar_Traders_LLP"] / f"Malabar_BankStatement_{m['bank_name']}_2026-03.pdf",
         [f"{m['bank_name'].replace('Bank', ' Bank')} - Account Statement (Synthetic)",
          f"Account holder: {m['holder']}", f"Account number: XXXXXXXX{rng.randint(1000, 9999)} IFSC: {m['ifsc']}",
          "Statement period: 01-03-2026 to 31-03-2026", f"Opening balance (INR): {_inr(opening)}"],
         rows, [f"Closing balance (INR): {_inr(closing)}"])

    # 2. Bhadra Hospitality LLP: the missing borrowing resolution
    _pdf(UPLOADS / by_folder["Bhadra_Hospitality_LLP"] / "Bhadra_KYC_BoardResolution_2026-01-10.pdf",
         ["Board Resolution for Borrowing (Synthetic)",
          "Resolved at a meeting held on 10-Jan-2026 for Bhadra Hospitality LLP that the entity may apply for a working "
          "capital facility of INR 45,00,000.00 from a financial institution.",
          "Authorised signatory: Designated Partner",
          f"Registered office: {dossiers['Bhadra_Hospitality_LLP']['registered_office']}"])

    # 3. Ozone Digital Marketing: the missing GSTR-3B for FY2025-26 Q3 (value = mean of the other quarters)
    o = dossiers["Ozone_Digital_Marketing_Private_Limited"]
    tv = round(mean(o["gst_q"].values()), 2)
    _pdf(UPLOADS / by_folder["Ozone_Digital_Marketing_Private_Limited"] / "Ozone_GSTReturn_GSTR3B_FY2025-26-Q3.pdf",
         ["GSTR-3B - Summary Return (Synthetic)",
          f"Legal name: {o.get('gst_legal_name', 'Ozone Digital Marketing Private Limited')} GSTIN: {o['gstin']}",
          "Tax period: FY2025-26-Q3 (Oct-Dec 2025) Date of filing: 20-Jan-2026",
          "3.1(a) Outward taxable supplies (other than zero rated, nil rated and exempted)"],
         [["Nature", "Taxable value (INR)", "CGST (INR)", "SGST (INR)", "IGST (INR)"],
          ["Outward taxable supplies", _inr(tv), _inr(tv * 0.09), _inr(tv * 0.09), "0.00"]])
    print(f"demo re-uploads -> {UPLOADS.relative_to(ROOT)}: " + ", ".join(sorted(p.parent.name + "/" + p.name for p in UPLOADS.glob("*/*.pdf"))))


if __name__ == "__main__":
    build()
