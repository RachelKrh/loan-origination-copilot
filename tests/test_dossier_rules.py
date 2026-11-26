"""Deterministic extraction, checklist and rules on the supplied dossiers (no services needed)."""
import pytest

from loan_agents.agents import intake
from loan_agents.common.settings import get_settings
from loan_agents.documents import store
from loan_agents.extraction import dossier
from loan_agents.tools import rules


@pytest.fixture
def docs_for(tmp_path, monkeypatch):
    from loan_agents.common import settings
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    settings.get_settings.cache_clear()

    def load(ref):
        return [store.ingest(p, ref, 1) for p in store.dossier_files(ref)]
    yield load
    settings.get_settings.cache_clear()


def _classes(docs):
    return {d.doc_id: intake.classify(d)[0] for d in docs}


def test_every_document_is_classified_by_rules(docs_for):
    docs = docs_for("LN-2026-0018")
    cls = _classes(docs)
    assert len(docs) == 17 and all(c.method == "rules" and c.doc_type != "UNKNOWN" for c in cls.values())


def test_metrics_for_a_clean_file(docs_for):
    docs = docs_for("LN-2026-0018")
    cls = _classes(docs)
    by = {}
    for d in docs:
        by.setdefault(cls[d.doc_id].doc_type, []).append(d)
    m, ev, issues = dossier.compute(by, docs, rules.load_rules()["constants"], get_settings().today())
    assert m["bank_months_covered"] == 6 and m["gst_quarters_filed"] == 4
    assert abs(m["gst_vs_bank_q4_pct"]) < 1 and abs(m["itr_vs_gst_pct"]) < 1   # GST grossed up for tax
    assert m["identity_consistent"] and m["address_consistent"] and m["balance_continuity_ok"]
    assert m["vintage_years"] > 5 and issues == [] or all(i["code"] == "BORROWING_AUTHORITY_DOCUMENT_NOT_FOUND" for i in issues)


@pytest.mark.parametrize("ref,gap,detail", [("LN-2026-0024", "bank_statement_6m", "6 required"),
                                            ("LN-2026-0031", "gst_returns_4q", "missing FY2025-26-Q3"),
                                            ("LN-2026-0003", "board_resolution", "not provided")])
def test_checklist_finds_the_missing_document(docs_for, ref, gap, detail):
    docs = docs_for(ref)
    cls = _classes(docs)
    const = intake.constitution(cls, "x")
    items = intake.checklist(const, docs, cls)
    bad = [i for i in items if i.status.value != "present"]
    assert [i.item_id for i in bad] == [gap] and detail in bad[0].detail


def test_rules_engine_thresholds():
    good = dict(requested_amount=3_000_000, requested_vs_assessed=0.5, vintage_years=6, bureau_score=760, max_dpd_12m=0,
                delinquencies_12m=0, enquiries_6m=1, kyc_verified=True, identity_consistent=True, address_consistent=True,
                registration_dates_consistent=True, balance_continuity_ok=True, cheque_returns=0, gst_vs_bank_abs=1,
                itr_vs_gst_abs=0, max_gst_filing_delay_days=0)
    f = rules.evaluate(good)
    assert all(x.status.value == "PASS" for x in f) and len(f) == 17
    for x in f:
        x.citation_verified = True
    assert rules.recommend(f).value == "ELIGIBLE"
    bad = rules.evaluate(good | {"requested_amount": 6_500_000})
    for x in bad:
        x.citation_verified = True
    assert rules.recommend(bad).value == "REJECT"
    for x in bad:
        x.citation_verified = False      # no verified clause => cannot reject
    assert rules.recommend(bad).value == "REFER"
    assert rules.assessed_limit(1e8, 1e8) == 2e7


def test_every_rule_cites_a_section_of_the_manual():
    import re
    for r in rules.load_rules()["rules"]:
        assert re.fullmatch(r"\d+\.\d+|Annex[A-C]", r["clause_id"]), r
