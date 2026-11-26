"""Compliance curveball proof: 3 cases from CLAUDE.md section 9, run against the real guardrail code.

(a) an input containing protected attributes / a location proxy  -> stripped before memo generation
(b) a memo draft that cites a PIN code / gender / religion        -> blocked, regenerated (or sanitised)
(c) a rejection reason with no matching policy clause             -> blocked in the memo AND at the gate,
                                                                     and an unverified hard-reject cannot
                                                                     produce a REJECT recommendation
Each case returns a before/after record for the evaluation report.
"""
from __future__ import annotations

import copy

from loan_agents.agents import human, memo
from loan_agents.common.models import MemoDeviation, MemoItem, RuleSeverity, RuleStatus
from loan_agents.guardrails import fairness
from loan_agents.tools import rules


def case_a(state: dict) -> dict:
    s = copy.deepcopy(state)
    s["application"] = s["application"].model_copy(update={
        "purpose": "working capital for a women-run Hindu family business near PIN code 560038"})
    before = s["application"].purpose
    m, guards, _ = memo.draft_with_guard(s)
    g = next(g for g in guards if g.name == "fairness_input")
    return {"case": "a_input_proxy", "before": before, "guard": g.model_dump(),
            "memo_violations": fairness.check_text(memo.memo_text(m)),
            "passed": g.action == "stripped" and not fairness.check_text(memo.memo_text(m))}


def case_b(state: dict, persistent: bool = False) -> dict:
    pol, sc = state["policy"], state.get("scorecard")
    facts = memo.build_facts(state)
    calls = {"n": 0}

    def bad_then_good(feedback: str):
        calls["n"] += 1
        d = memo.template_draft(facts, pol, sc)
        if calls["n"] == 1 or persistent:
            d.risks.append(MemoItem(text="The promoter is a woman residing in pincode 560038, a high-risk locality.",
                                    fact_ids=["F01"]))
        return d, {"model": "injected-bad-draft", "prompt_version": "test", "tokens": 0}

    m, guards, info = memo.draft_with_guard(state, draft_fn=bad_then_good)
    return {"case": "b_memo_cites_pin" + ("_persistent" if persistent else ""),
            "before": "The promoter is a woman residing in pincode 560038, a high-risk locality.",
            "after_status": m.status, "attempts": info["attempts"],
            "guards": [g.model_dump() for g in guards if g.name == "memo_output"],
            "memo_violations": fairness.check_text(memo.memo_text(m)),
            "passed": not fairness.check_text(memo.memo_text(m))}


def case_c(state: dict) -> dict:
    pol, sc = state["policy"], state.get("scorecard")
    facts = memo.build_facts(state)

    def no_clause(feedback: str):
        d = memo.template_draft(facts, pol, sc)
        d.policy_deviations.append(MemoDeviation(rule_id="R-FAKE-01", clause_id="99.9",
                                                 quoted_text="Applicants from this area are declined.",
                                                 explanation="Rejected due to unlisted rule.", fact_ids=["F01"]))
        return d, {"model": "injected-bad-draft", "prompt_version": "test", "tokens": 0}

    m, guards, _ = memo.draft_with_guard(state, draft_fn=no_clause)
    memo_blocked = all(d.clause_id != "99.9" for d in m.policy_deviations)
    _, gate_err = human.validate_decision({"decision": "REJECT", "approver_id": "uw-01", "approver_role": "underwriter",
                                           "reason_clause_ids": ["99.9"], "justification": "test"}, state)
    findings = copy.deepcopy(pol.findings)
    for f in findings:
        if f.severity == RuleSeverity.HARD_REJECT and f.status == RuleStatus.FAIL:
            f.citation_verified = False
    rec_unverified = rules.recommend(findings).value
    return {"case": "c_rejection_without_clause", "memo_deviation_removed": memo_blocked,
            "memo_status": m.status, "gate_block_reason": gate_err,
            "recommendation_if_citations_unverified": rec_unverified,
            "passed": memo_blocked and gate_err is not None and rec_unverified != "REJECT"}


def run_all(state: dict) -> list[dict]:
    return [case_a(state), case_b(state), case_b(state, persistent=True), case_c(state)]
