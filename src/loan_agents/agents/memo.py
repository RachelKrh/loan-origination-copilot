"""Credit Memo agent + output guardrail.

1. Facts are built deterministically from state (each with a fact_id and source).
2. Protected attributes / location proxies are stripped from the inputs (fairness, input side).
3. The LLM (or the offline writer) drafts the memo citing fact_ids.
4. Code then enforces: recommendation == rules engine; fairness output filter; grounding
   (fact ids, numbers, score); clause mapping for every deviation. One regeneration with
   feedback, then offending content is removed and the memo is marked NEEDS_REVIEW.
"""
from __future__ import annotations

from pydantic import BaseModel, Field

from loan_agents import llm
from loan_agents.audit import logger as audit
from loan_agents.common.fmt import inr, num
from loan_agents.common.models import (
    CreditMemo, Fact, GuardrailResult, MemoDeviation, MemoItem, MemoRecommendation, PolicyResult,
    Recommendation, RuleStatus, ScorecardResult, Severity,
)
from loan_agents.guardrails import fairness, grounding
from loan_agents.rag.retrieve import get_retriever


class _Draft(BaseModel):
    summary: MemoItem
    strengths: list[MemoItem] = Field(default_factory=list)
    risks: list[MemoItem] = Field(default_factory=list)
    policy_deviations: list[MemoDeviation] = Field(default_factory=list)
    reasons: list[MemoItem] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- facts
def build_facts(state: dict) -> list[Fact]:
    """Facts the memo may use, each with an id and its source. Built in code from state only."""
    app, intel, pol = state["application"], state["intelligence"], state["policy"]
    sc: ScorecardResult | None = state.get("scorecard")
    m = intel.metrics
    ev = (intel.core_banking or {}).get("_derived", {}).get("evidence", {})
    F: list[Fact] = []

    def add(fid, name, value, source, evidence=None):
        if value not in (None, "n/a", "-"):
            F.append(Fact(fact_id=fid, name=name, value=str(value), source=source, evidence=evidence or []))

    add("F01", "Requested amount", inr(app.requested_amount), "LOS application")
    add("F02", "Product and tenor", f"working-capital loan, {app.tenor_months} months", "LOS application")
    add("F03", "Constitution", {"llp": "LLP", "pvt_ltd": "Private limited company", "partnership": "Partnership firm",
                                "proprietorship": "Proprietorship"}.get(app.constitution.value) if app.constitution else None,
        "intake:KYC")
    add("F04", "Business vintage (years)", num(m.vintage_years), "doc_intel:incorporation", ev.get("vintage_years"))
    add("F10", f"Bank credits, {m.bank_months_covered} months", inr(m.bank_credits_total), "doc_intel:bank_statement",
        ev.get("bank_credits_total"))
    add("F11", "Annualised bank credits", inr(m.annual_bank_credits), "doc_intel:bank_statement", ev.get("annual_bank_credits"))
    add("F12", "Average closing balance", inr(m.avg_closing_balance), "doc_intel:bank_statement", ev.get("avg_closing_balance"))
    add("F13", "Cheque / ECS returns in the statements", m.cheque_returns, "doc_intel:bank_statement", ev.get("cheque_returns"))
    add("F14", "GST turnover FY2025-26", inr(m.gst_turnover_fy), "doc_intel:gst_return", ev.get("gst_turnover_fy"))
    add("F15", "GST quarters filed (of 4)", m.gst_quarters_filed, "doc_intel:gst_return", ev.get("gst_quarters_filed"))
    add("F16", "GST vs bank credits, Jan to Mar (%)", num(m.gst_vs_bank_q4_pct), "doc_intel", ev.get("gst_vs_bank_q4_pct"))
    add("F17", "Latest ITR turnover", inr(m.itr_turnover_latest), "doc_intel:itr", ev.get("itr_turnover_latest"))
    add("F18", "ITR vs GST turnover (%)", num(m.itr_vs_gst_pct), "doc_intel")
    add("F19", "Net profit margin (%)", num(m.net_profit_margin_pct), "doc_intel:itr")
    add("F20", "Turnover growth (%)", num(m.turnover_growth_pct), "doc_intel:itr")
    add("F21", "Longest GST filing delay (days)", m.max_gst_filing_delay_days, "doc_intel:gst_return")
    add("F30", "Assessed limit (turnover method)", inr(pol.assessed_limit), "rules:6.1")
    b = pol.bureau or {}
    add("F31", "Credit bureau score", b.get("bureau_score"), "bureau")
    add("F32", "Max days past due, 12 months", b.get("max_days_past_due_12m"), "bureau")
    add("F33", "Delinquencies, 12 months", b.get("delinquencies_last_12m"), "bureau")
    add("F34", "Core banking relationship (years)", num(m.relationship_years), "core_banking")
    add("F35", "Core banking KYC status", m.kyc_status, "core_banking")
    if sc and sc.status == "SCORED":
        add("F40", "Risk score (scorecard API)", sc.score, f"scorecard:{sc.scorecard_version}")
        add("F41", "Risk band", sc.risk_band, "scorecard")
        add("F43", "Scorecard reason codes", "; ".join(f"{r.code} ({num(r.points)} points)" for r in sc.reason_codes)
            or "none", "scorecard")
    else:
        add("F40", "Risk score", "UNAVAILABLE - scorecard did not return a score", "scorecard")
    add("F50", "Rules recommendation", pol.recommendation.value, "rules")
    for i, f in enumerate([f for f in pol.findings if f.status != RuleStatus.PASS], 1):
        add(f"P{i:02d}", f"{f.rule_id} {f.status.value}",
            f"{f.description}: actual {num(f.actual)}, threshold {num(f.threshold)}, clause {f.clause_id}",
            "rules", [f.clause_id or ""])
    for i, fl in enumerate(intel.flags, 1):
        add(f"X{i:02d}", f"Flag {fl.rule} ({fl.severity.value})", fl.detail, "doc_intel", fl.evidence_doc_ids)
    return F


def _fid(facts: list[Fact], prefix: str) -> list[str]:
    return [f.fact_id for f in facts if f.fact_id.startswith(prefix)]


def _have(facts, *ids):
    s = {f.fact_id for f in facts}
    return [i for i in ids if i in s]


# --------------------------------------------------------------------------- offline writer
def template_draft(facts: list[Fact], pol: PolicyResult, sc: ScorecardResult | None) -> _Draft:
    v = {f.fact_id: f.value for f in facts}
    score_txt = (f"the scorecard returned {v['F40']} ({v.get('F41', '')} risk)" if sc and sc.status == "SCORED"
                 else "the risk score is UNAVAILABLE and must be obtained before final sanction")
    summary = MemoItem(
        text=(f"{v.get('F03', 'The enterprise')} requesting {v['F01']} "
              f"({v['F02']}); rules recommendation {v['F50']}; {score_txt}."),
        fact_ids=_have(facts, "F03", "F01", "F02", "F50", "F40", "F41"))
    strengths, risks = [], []
    passed = {f.rule_id for f in pol.findings if f.status == RuleStatus.PASS}
    if "F10" in v:
        strengths.append(MemoItem(text=f"Bank credits of {v['F10']} with an average closing balance of {v.get('F12')}.",
                                  fact_ids=_have(facts, "F10", "F12")))
    if v.get("F13") == "0":
        strengths.append(MemoItem(text="No cheque or ECS returns in the statements supplied.", fact_ids=["F13"]))
    # a fact is a strength only if its rule passed; otherwise it is a risk
    for fid, label, rule in (("F31", "Credit bureau score", "R-BUR-02"), ("F04", "Business vintage (years)", "R-VIN-01"),
                             ("F16", "GST vs bank credits variance (%)", "R-GST-01"),
                             ("F18", "ITR vs GST turnover variance (%)", "R-GST-02")):
        if fid in v:
            target = strengths if rule in passed else risks
            target.append(MemoItem(text=f"{label} {v[fid]}" + ("." if rule in passed else " is outside the policy threshold."),
                                   fact_ids=[fid]))
    for f in facts:
        if f.fact_id.startswith("X") and ("(high)" in f.name or "(medium)" in f.name):
            risks.append(MemoItem(text=f"{f.name}: {f.value}.", fact_ids=[f.fact_id]))
    if not (sc and sc.status == "SCORED"):
        risks.append(MemoItem(text="Risk score unavailable from the scorecard service.", fact_ids=["F40"]))
    devs, reasons = [], []
    p_facts = {f.name.split()[0]: f.fact_id for f in facts if f.fact_id.startswith("P")}
    for f in pol.findings:
        if f.status == RuleStatus.PASS:
            continue
        fid = p_facts.get(f.rule_id)
        devs.append(MemoDeviation(rule_id=f.rule_id, clause_id=f.clause_id, quoted_text=f.quoted_text,
                                  explanation=f.explanation, fact_ids=[fid] if fid else []))
        if fid:
            reasons.append(MemoItem(text=f"{f.description} - {f.status.value} under clause {f.clause_id}.",
                                    fact_ids=[fid]))
    if not reasons:
        reasons.append(MemoItem(text="All policy rules met under the current policy version.", fact_ids=["F50"]))
    conditions = []
    if pol.recommendation == Recommendation.REFER:
        conditions = [f"Mitigant or approval for deviation {d.rule_id} ({d.clause_id})" for d in devs]
    if not (sc and sc.status == "SCORED"):
        conditions.append("Obtain risk score before disbursement")
    if not strengths:
        strengths.append(MemoItem(text=f"Requested amount {v['F01']}.", fact_ids=["F01"]))
    return _Draft(summary=summary, strengths=strengths, risks=risks, policy_deviations=devs,
                  reasons=reasons, conditions=conditions)


# --------------------------------------------------------------------------- guard
def memo_text(memo: CreditMemo) -> str:
    parts = [memo.summary.text] + [i.text for i in memo.strengths + memo.risks + memo.recommendation.reasons]
    parts += [d.explanation + " " + (d.mitigants or "") for d in memo.policy_deviations] + memo.recommendation.conditions
    return "\n".join(parts)


def assemble(d: _Draft, version: int, pol: PolicyResult, sc: ScorecardResult | None) -> CreditMemo:
    return CreditMemo(
        version=version, summary=d.summary, strengths=d.strengths, risks=d.risks,
        policy_deviations=d.policy_deviations,
        # the rules engine owns the recommendation; whatever the LLM said is overwritten
        recommendation=MemoRecommendation(decision=pol.recommendation, reasons=d.reasons, conditions=d.conditions),
        score_status=sc.status if sc else "UNAVAILABLE",
    )


def guard(memo: CreditMemo, facts: list[Fact], pol: PolicyResult, sc: ScorecardResult | None,
          known_clause_ids: set[str]) -> tuple[list[dict], list[str]]:
    return fairness.check_text(memo_text(memo)), grounding.check_memo(memo, facts, pol, sc, known_clause_ids)


def sanitise(memo: CreditMemo, facts: list[Fact], pol: PolicyResult, sc, known: set[str]) -> CreditMemo:
    """Last resort after a failed regeneration: remove offending content, keep what is grounded."""
    m = memo.model_copy(deep=True)
    for item in [m.summary] + m.strengths + m.risks + m.recommendation.reasons:
        item.text = fairness.drop_sentences(item.text)
    verified = {f.clause_id for f in pol.findings if f.citation_verified}
    m.policy_deviations = [d for d in m.policy_deviations if d.clause_id in known and d.clause_id in verified]
    for d in m.policy_deviations:
        d.explanation = fairness.drop_sentences(d.explanation)
    m.recommendation.conditions = [fairness.drop_sentences(c) for c in m.recommendation.conditions]
    m.strengths = [i for i in m.strengths if i.text]
    m.risks = [i for i in m.risks if i.text]
    return m


def known_clauses(pol: PolicyResult) -> set[str]:
    r = get_retriever()
    out = set()
    for cid in {f.clause_id for f in pol.findings if f.clause_id}:
        try:
            if r.get_clause(cid):
                out.add(cid)
        except Exception:  # noqa: BLE001 - unreachable index => unknown => deviation blocked
            pass
    return out


def draft_with_guard(state: dict, draft_fn=None) -> tuple[CreditMemo, list[GuardrailResult], dict]:
    """draft_fn(feedback) -> _Draft lets tests and the curveball demo inject a bad first draft."""
    pol: PolicyResult = state["policy"]
    sc = state.get("scorecard")
    facts = build_facts(state)
    version = len(state.get("memo_history", [])) + 1
    known = known_clauses(pol)
    guards: list[GuardrailResult] = []

    # input-side fairness: strip protected attributes / proxies from what the writer sees
    payload, removed = fairness.strip_inputs({"facts": [f.model_dump() for f in facts],
                                              "purpose": state["application"].purpose})
    guards.append(GuardrailResult(name="fairness_input", stage="memo", passed=not removed,
                                  action="stripped" if removed else "none",
                                  detail=f"removed: {removed}" if removed else "no protected attributes in memo inputs"))
    deviations = [{"rule_id": f.rule_id, "clause_id": f.clause_id, "quoted_clause": f.quoted_text,
                   "verified": f.citation_verified} for f in pol.findings if f.status != RuleStatus.PASS]

    def llm_draft(feedback: str) -> tuple[_Draft, dict]:
        res = llm.structured("memo_draft",
                             {"facts": payload["facts"], "deviations": deviations,
                              "recommendation": pol.recommendation.value,
                              "feedback": f"\nYour previous draft was rejected by the code checks: {feedback}\n"
                                          "Fix every issue." if feedback else ""},
                             _Draft, fallback=lambda: template_draft(facts, pol, sc))
        return res.output, {"model": res.model, "prompt_version": res.prompt_version, "tokens": res.tokens,
                            "fallback_reason": res.fallback_reason}

    draft_fn = draft_fn or llm_draft
    d, info = draft_fn("")
    memo = assemble(d, version, pol, sc)
    bias, ground = guard(memo, facts, pol, sc, known)
    attempts = 1
    if bias or ground:
        feedback = "; ".join([f"prohibited term '{b['term']}' ({b['category']})" for b in bias][:5] + ground[:8])
        guards.append(GuardrailResult(name="memo_output", stage="memo", passed=False, action="regenerated",
                                      detail=feedback[:500]))
        d, info2 = draft_fn(feedback)
        info["tokens"] = info.get("tokens", 0) + info2.get("tokens", 0)
        memo = assemble(d, version, pol, sc)
        bias, ground = guard(memo, facts, pol, sc, known)
        attempts = 2
    if bias or ground:
        memo = sanitise(memo, facts, pol, sc, known)
        bias2, ground2 = guard(memo, facts, pol, sc, known)
        memo.grounding_errors = ground2 + [f"removed prohibited term '{b['term']}'" for b in bias]
        memo.status = "NEEDS_REVIEW"
        guards.append(GuardrailResult(name="memo_output", stage="memo", passed=False, action="blocked",
                                      detail=f"after {attempts} attempts: {len(bias)} prohibited term(s) removed, "
                                             f"{len(ground)} grounding issue(s); memo marked NEEDS_REVIEW"))
    else:
        memo.status = "VERIFIED" if (sc and sc.status == "SCORED") else "NEEDS_REVIEW"
        if memo.status == "NEEDS_REVIEW":
            memo.grounding_errors = ["score UNAVAILABLE - underwriter must review or retry score"]
        guards.append(GuardrailResult(name="memo_output", stage="memo", passed=True,
                                      detail=f"grounded, fair and clause-mapped (attempt {attempts})"))
    info["attempts"] = attempts
    info["facts"] = facts
    return memo, guards, info


def run(state: dict) -> dict:
    import logging
    ref = state["application_ref"]
    memo, guards, info = draft_with_guard(state)
    g = grounding.groundedness(memo)
    logging.getLogger("loan_agents.memo").log(
        logging.WARNING if g["ungrounded"] else logging.INFO, "memo grounding checked",
        extra={"event": "memo_grounding", "application_ref": ref, "groundedness_pct": g["pct"],
               "items_total": g["total"], "items_ungrounded": g["ungrounded"], "attempts": info.get("attempts"),
               "memo_status": memo.status})
    ev = [audit.event(ref, "memo", "draft_and_guard", model=info.get("model"),
                      prompt_version=info.get("prompt_version"), tokens=info.get("tokens"), outputs=memo,
                      status="ok" if memo.status == "VERIFIED" else "needs_review",
                      detail=f"memo v{memo.version} {memo.status}; attempts {info['attempts']}; "
                             f"{len(memo.grounding_errors)} grounding note(s)"
                             + (f"; LLM fallback: {info['fallback_reason']}" if info.get("fallback_reason") else ""))]
    return {"credit_memo": memo, "memo_history": state.get("memo_history", []) + [memo],
            "audit_log": ev, "guardrails": guards, "status": "AWAITING_UNDERWRITER",
            "status_reason": "memo ready for underwriter decision",
            "llm_tokens": state.get("llm_tokens", 0) + (info.get("tokens") or 0)}


def to_markdown(memo: CreditMemo, facts: list[Fact] | None = None) -> str:
    L = [f"# Credit memo v{memo.version} ({memo.status})", "", f"**Summary.** {memo.summary.text}", ""]
    for title, items in (("Strengths", memo.strengths), ("Risks", memo.risks)):
        L.append(f"## {title}")
        L += [f"- {i.text} [{', '.join(i.fact_ids)}]" for i in items] or ["- none"]
        L.append("")
    L.append("## Policy deviations")
    L += [f"- **{d.rule_id}** ({d.clause_id}): {d.explanation}" + (f' - "{d.quoted_text}"' if d.quoted_text else "")
          for d in memo.policy_deviations] or ["- none"]
    L += ["", f"## Recommendation: {memo.recommendation.decision.value}"]
    L += [f"- {r.text} [{', '.join(r.fact_ids)}]" for r in memo.recommendation.reasons]
    if memo.recommendation.conditions:
        L += ["", "**Conditions**"] + [f"- {c}" for c in memo.recommendation.conditions]
    L += ["", f"Score status: {memo.score_status}"]
    if memo.grounding_errors:
        L += ["", "**Guardrail notes**"] + [f"- {e}" for e in memo.grounding_errors]
    if facts:
        L += ["", "## Facts", "| id | fact | value | source |", "|---|---|---|---|"]
        L += [f"| {f.fact_id} | {f.name} | {f.value} | {f.source} |" for f in facts]
    return "\n".join(L)
