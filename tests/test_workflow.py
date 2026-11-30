"""End-to-end workflow tests against the real mock bank APIs and the real policy RAG service."""
import pytest

from conftest import fault
from loan_agents import service
from loan_agents.auth import get_user

KAVERY, MALABAR, BHADRA, OZONE, THAR, LONAVALA = ("LN-2026-0018", "LN-2026-0024", "LN-2026-0003", "LN-2026-0031",
                                                  "LN-2026-0045", "LN-2026-0022")


def test_happy_path_to_los(workspace, uw):
    v = service.start(KAVERY)
    s = v.values
    assert v.waiting_for == "underwriter_decision"
    assert not s["intake"].has_blocking_gaps and s["application"].constitution.value == "partnership"
    assert s["policy"].recommendation.value == "ELIGIBLE"
    assert all(f.citation_verified for f in s["policy"].findings)
    assert s["scorecard"].status == "SCORED" and 300 <= s["scorecard"].score <= 900
    assert s["credit_memo"].status == "VERIFIED"
    v = service.decide_as(KAVERY, uw, "APPROVE", justification="Clean file, all checks met.")
    assert v.status == "WRITTEN_TO_LOS"
    assert v.values["los_result"].verified
    assert v.values["human_decision"].approval_token.startswith("APR-")


@pytest.mark.parametrize("ref,item", [(MALABAR, "bank_statement_6m"), (BHADRA, "board_resolution"),
                                      (OZONE, "gst_returns_4q")])
def test_incomplete_files_are_never_scored(workspace, ref, item):
    v = service.start(ref)
    assert v.waiting_for == "applicant_documents"
    gaps = [c.item_id for c in v.values["intake"].checklist if c.status.value != "present"]
    assert gaps == [item]
    assert "scorecard_score" not in v.values.get("tool_calls", {})   # the API was never called
    assert "Dear Applicant" in v.values["intake"].applicant_request_draft
    assert "approved" not in v.values["intake"].applicant_request_draft.lower()


def test_round_two_reupload_completes_the_file(workspace):
    service.start(MALABAR)
    v = service.submit_documents(MALABAR, None, "analyst-01")
    assert v.values["round"] == 2 and v.waiting_for == "underwriter_decision"
    assert v.values["policy"].recommendation.value == "ELIGIBLE"


@pytest.mark.parametrize("ref,rule", [("LN-2026-0004", "R-GST-01"), ("LN-2026-0019", "R-ID-01"),
                                      ("LN-2026-0020", "R-ID-01"), ("LN-2026-0010", "R-CONT-01"),
                                      ("LN-2026-0039", "R-GST-02"), ("LN-2026-0017", "R-DATE-01")])
def test_answer_key_flaws_become_clause_mapped_referrals(workspace, ref, rule):
    v = service.start(ref)
    pol = v.values["policy"]
    assert pol.recommendation.value == "REFER"
    f = next(f for f in pol.findings if f.rule_id == rule)
    assert f.status.value == "REFER" and f.citation_verified and f.clause_id


def test_reject_needs_a_supported_clause_mapped_reason(workspace, uw):
    service.start(THAR)
    v = service.decide_as(THAR, uw, "REJECT", justification="No reason chosen")
    assert v.status == "AWAITING_UNDERWRITER" and "must cite" in v.status_reason
    v = service.decide_as(THAR, uw, "REJECT", justification="Wrong reason", reason_codes=["R-BUR-01"])
    assert "not supported" in v.status_reason
    v = service.decide_as(THAR, uw, "APPROVE", justification="Trying to approve above the cap")
    assert "cap" in v.status_reason
    v = service.decide_as(THAR, uw, "REJECT", justification="Above the cap.", reason_codes=["R-AMT-01"])
    assert v.status == "WRITTEN_TO_LOS" and v.values["human_decision"].reason_clause_ids == ["14.1"]


def test_bureau_hard_reject(workspace):
    v = service.start(LONAVALA)
    pol = v.values["policy"]
    assert pol.recommendation.value == "REJECT"
    assert {"R-BUR-01", "R-DPD-01"} <= {f.rule_id for f in pol.findings if f.status.value == "FAIL"}


def test_only_an_underwriter_can_decide(workspace):
    service.start(KAVERY)
    with pytest.raises(service.AuthError):
        service.decide_as(KAVERY, get_user("analyst-01"), "APPROVE")
    with pytest.raises(service.AuthError):
        service.decide(KAVERY, "uw-01", "wrong-password", "APPROVE")


def test_scorecard_outage_then_retry(workspace, services, uw):
    fault(services, "scorecard", {"mode": "error", "status_code": 503})
    v = service.start("LN-2026-0030")
    sc = v.values["scorecard"]
    assert sc.status == "UNAVAILABLE" and sc.error.attempts == 3 and sc.score is None
    assert v.values["credit_memo"].status == "NEEDS_REVIEW"
    v = service.decide_as("LN-2026-0030", uw, "APPROVE")
    assert "requires a written justification" in v.status_reason
    fault(services, "scorecard", None)
    v = service.decide_as("LN-2026-0030", uw, "RETRY_SCORE")
    assert v.values["scorecard"].status == "SCORED" and v.values["credit_memo"].version == 2


def test_los_outage_then_ops_retry(workspace, services, uw):
    service.start(KAVERY)
    fault(services, "los", {"mode": "error", "status_code": 503})
    v = service.decide_as(KAVERY, uw, "APPROVE", justification="Clean file.")
    assert v.waiting_for == "ops_retry" and v.values["los_result"].status == "FAILED"
    fault(services, "los", None)
    v = service.retry_write(KAVERY, "uw-01")
    assert v.status == "WRITTEN_TO_LOS" and v.values["los_result"].verified


def test_policy_rag_down_means_no_rejection(workspace, monkeypatch):
    from loan_agents.common import settings
    from loan_agents.rag import retrieve
    monkeypatch.setenv("RAG_BASE_URL", "http://127.0.0.1:9")
    settings.get_settings.cache_clear()
    retrieve.reset_retriever()
    v = service.start(THAR)
    pol = v.values["policy"]
    assert not any(f.citation_verified for f in pol.findings)
    assert pol.recommendation.value == "REFER"   # an unverified hard reject cannot produce REJECT


def test_send_back_returns_to_documents(workspace, uw):
    service.start(KAVERY)
    v = service.decide_as(KAVERY, uw, "SEND_BACK", justification="Please share the March stock statement.")
    assert v.waiting_for == "applicant_documents"
    assert "March stock statement" in v.values["intake"].applicant_request_draft


def test_agent_trace_lists_every_stage(workspace):
    service.start(KAVERY)
    runs = service.trace(KAVERY)
    assert [r.node for r in runs] == ["load", "intake", "doc_intel", "policy", "scorecard", "memo", "confidence", "human_gate"]
    assert runs[-1].pending
    intake = next(r for r in runs if r.node == "intake").outputs["intake"]
    assert {c.method for c in intake.classifications} == {"rules"}


def test_curveball_cases(workspace):
    from loan_agents.curveball import run_all
    service.start(THAR)
    results = run_all(service.view(THAR).values)
    assert all(r["passed"] for r in results), results


def test_no_raw_pii_in_audit_or_prompts(workspace):
    from loan_agents.audit import logger as audit
    from loan_agents.common.settings import get_settings
    from loan_agents.guardrails.pii import find_pii
    service.start(KAVERY)
    for e in audit.read(KAVERY):
        assert not find_pii(e.detail)
    p = get_settings().data_dir / "prompts" / "captured.jsonl"
    if p.exists():
        assert not find_pii(p.read_text())
