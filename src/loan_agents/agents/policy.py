"""Policy agent (rules + RAG). Rules code decides PASS/FAIL; RAG supplies the clause text; the
LLM only explains. Every finding carries a clause ID; a citation is "verified" only when the
quoted text is found in that clause in the policy index.
"""
from __future__ import annotations

import logging
import re

from pydantic import BaseModel

from loan_agents import llm
from loan_agents.audit import logger as audit
from loan_agents.common.fmt import num
from loan_agents.common.models import GuardrailResult, PolicyFinding, PolicyResult, RuleStatus
from loan_agents.guardrails import fairness
from loan_agents.rag.retrieve import RetrieverUnavailable, get_retriever, verify_citation
from loan_agents.tools import rules
from loan_agents.tools.registry import ToolBox


class _Explanation(BaseModel):
    rule_id: str
    explanation: str


class _Explanations(BaseModel):
    items: list[_Explanation]


def rule_facts(state: dict, bureau: dict | None) -> tuple[dict, float | None]:
    """Inputs to the rules engine. Every value is from code (extraction, LOS, bureau, core banking)."""
    app = state["application"]
    m = state["intelligence"].metrics
    limit = rules.assessed_limit(m.itr_turnover_latest, m.gst_turnover_fy)
    b = bureau or {}
    absval = lambda v: abs(v) if v is not None else None  # noqa: E731
    facts = {
        "requested_amount": app.requested_amount,
        "requested_vs_assessed": round(app.requested_amount / limit, 3) if limit else None,
        "vintage_years": m.vintage_years,
        "bureau_score": b.get("bureau_score"),
        "max_dpd_12m": b.get("max_days_past_due_12m"),
        "delinquencies_12m": b.get("delinquencies_last_12m"),
        "enquiries_6m": b.get("enquiries_last_6m"),
        "kyc_verified": (m.kyc_status == "verified") if m.kyc_status else None,
        "identity_consistent": m.identity_consistent,
        "address_consistent": m.address_consistent,
        "registration_dates_consistent": m.registration_dates_consistent,
        "balance_continuity_ok": m.balance_continuity_ok,
        "cheque_returns": m.cheque_returns,
        "gst_vs_bank_abs": absval(m.gst_vs_bank_q4_pct),
        "itr_vs_gst_abs": absval(m.itr_vs_gst_pct),
        "max_gst_filing_delay_days": m.max_gst_filing_delay_days,
    }
    return facts, limit


STOP = {"the", "of", "and", "a", "an", "in", "to", "for", "with", "within", "at", "least", "not", "than", "is",
        "be", "or", "on", "by", "from", "all", "no", "last", "more", "above", "below"}


def best_sentence(text: str, query: str) -> str:
    """The complete sentence of the retrieved passage that best matches the rule (quoted verbatim)."""
    q = set(re.findall(r"[a-z0-9]+", query.lower())) - STOP
    sents = [x.strip() for x in re.split(r"(?<=[.;])\s+", text.strip()) if x.strip()]
    whole = [x for x in sents if x[0].isupper() and x.endswith((".", ";"))] or sents
    return max(whole, key=lambda x: (len(q & set(re.findall(r"[a-z0-9]+", x.lower()))), -abs(len(x) - 180)))


def cite(findings: list[PolicyFinding]) -> tuple[str, list[str]]:
    """Attach clause quote/page from the RAG backend and verify each citation."""
    errors: list[str] = []
    try:
        r = get_retriever()
    except Exception as e:  # noqa: BLE001
        return "unavailable", [f"policy retriever init failed: {e}"]
    for f in findings:
        try:
            q = f"{f.query} {f.description}".strip()
            hits = r.search(q, k=1, clause_id=f.clause_id)
            chunk = hits[0] if hits else r.get_clause(f.clause_id)
            if chunk is None:
                f.citation_verified = False
                f.explanation = f"clause {f.clause_id} not found in policy index"
                continue
            quote = best_sentence(chunk.text, q)
            ok, src = verify_citation(r, f.clause_id, quote)
            f.quoted_text, f.page, f.clause_text = quote, chunk.page, chunk.text
            f.clause_source, f.section_title = chunk.source_doc, chunk.section_title
            f.chunk_id, f.retrieval_score = chunk.chunk_id, chunk.score
            f.policy_version = chunk.version or f.policy_version
            f.citation_verified = ok
        except RetrieverUnavailable as e:
            f.citation_verified = False
            errors.append(str(e))
    return r.name, sorted(set(errors))


def _template_expl(f: PolicyFinding) -> str:
    head = {"PASS": "Meets policy", "REFER": "Deviation - referral required", "FAIL": "Fails policy",
            "NOT_EVALUABLE": "Cannot be evaluated - input missing"}[f.status.value]
    return (f"{head}: actual {num(f.actual)} vs threshold {num(f.threshold)} "
            f"({f.clause_id}{', p.' + str(f.page) if f.page else ''}).")


def run(state: dict) -> dict:
    ref = state["application_ref"]
    tb = ToolBox("policy", state.get("tool_calls"))
    out = tb.call("bureau_score", state["application"].customer_id)
    bureau = out.json if out.ok else None
    errors = [] if out.ok else [f"bureau unavailable: {out.error_type}"]

    facts, limit = rule_facts(state, bureau)
    findings = rules.evaluate(facts)
    retriever_name, cite_errors = cite(findings)
    errors += cite_errors

    non_pass = [f for f in findings if f.status != RuleStatus.PASS]
    for f in findings:
        f.explanation = f.explanation or _template_expl(f)
    tokens, res = 0, None
    if non_pass:
        res = llm.structured(
            "policy_explain",
            {"findings": [{"rule_id": f.rule_id, "description": f.description, "status": f.status.value,
                           "actual": f.actual, "threshold": f.threshold, "clause_id": f.clause_id,
                           "quoted_clause": f.quoted_text} for f in non_pass]},
            _Explanations,
            fallback=lambda: _Explanations(items=[_Explanation(rule_id=f.rule_id, explanation=_template_expl(f))
                                                  for f in non_pass]))
        tokens = res.tokens
        by_rule = {e.rule_id: e.explanation for e in res.output.items}
        for f in non_pass:
            e = by_rule.get(f.rule_id)
            if e and not fairness.check_text(e):
                f.explanation = e[:600]

    unverified = [f.rule_id for f in non_pass if not f.citation_verified]
    rec = rules.recommend(findings)
    cit_pct = round(100 * (len(non_pass) - len(unverified)) / len(non_pass), 1) if non_pass else 100.0
    logging.getLogger("loan_agents.policy").log(
        logging.WARNING if unverified else logging.INFO, "policy citations checked",
        extra={"event": "policy_check", "application_ref": ref, "citations_total": len(non_pass),
               "citations_unverified": len(unverified), "citation_pct": cit_pct, "recommendation": rec.value})
    guards = []
    guards.append(GuardrailResult(
        name="clause_mapping", stage="policy", passed=not unverified,
        action="flagged" if unverified else "none",
        detail=(f"citation not verified for {unverified}; these cannot be rejection reasons"
                if unverified else f"all {len(non_pass)} non-pass findings cite a verified clause")))

    result = PolicyResult(recommendation=rec, findings=findings, bureau=bureau, assessed_limit=limit,
                          policy_version=rules.load_rules()["policy_version"], retriever=retriever_name)
    ev = [audit.event(ref, "policy", "rules_and_citations", tool="bureau_score",
                      model=res.model if res else None, prompt_version=res.prompt_version if res else None,
                      tokens=tokens, outputs=result,
                      detail=f"recommendation {rec.value}; {len(non_pass)} non-pass; retriever {retriever_name}; "
                             f"unverified {unverified}")]
    return {"policy": result, "tool_calls": tb.counts, "audit_log": ev, "errors": errors,
            "guardrails": guards, "llm_tokens": state.get("llm_tokens", 0) + tokens}
