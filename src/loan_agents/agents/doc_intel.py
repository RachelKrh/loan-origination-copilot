"""Document Intelligence agent: compute metrics in code, flag cross-document mismatches.

Every figure comes from extraction/dossier.py (R3's field extractor + our metric code); cross-document
checks reuse R3's validators. Core banking (accounts, KYC) is a tool call. LLM role: a short narrative of
the computed metrics, checked for invented numbers and prohibited terms before it is kept.
"""
from __future__ import annotations

from pydantic import BaseModel

from loan_agents import llm
from loan_agents.audit import logger as audit
from loan_agents.common.fmt import inr, num
from loan_agents.common.models import (
    CrossCheckFlag, GuardrailResult, IntelligenceMetrics, IntelligenceResult, Severity, StoredDocument,
)
from loan_agents.common.settings import get_settings
from loan_agents.extraction import dossier
from loan_agents.guardrails import fairness
from loan_agents.guardrails.grounding import numbers_in
from loan_agents.tools.registry import ToolBox
from loan_agents.tools.rules import load_rules

# R3 validation code -> (flag rule, severity). Completeness codes are handled by the Intake checklist.
R3_FLAGS = {
    "GSTIN_MISMATCH": ("GSTIN_MISMATCH", Severity.HIGH),
    "NAME_MISMATCH": ("NAME_MISMATCH", Severity.HIGH),
    "ADDRESS_MISMATCH": ("ADDRESS_MISMATCH", Severity.MEDIUM),
    "REGISTRATION_DATE_CONFLICT": ("REGISTRATION_DATE_CONFLICT", Severity.MEDIUM),
    "BALANCE_RECONCILIATION": ("BALANCE_BREAK", Severity.HIGH),
    "OPENING_CLOSING_BALANCE_GAP": ("BALANCE_BREAK", Severity.HIGH),
    "STATEMENT_DATE_CONFLICT": ("STATEMENT_DATE_CONFLICT", Severity.MEDIUM),
    "DUPLICATE_GST_PERIOD": ("DUPLICATE_GST_PERIOD", Severity.MEDIUM),
    "DOCUMENT_PROCESSING_ERROR": ("UNREADABLE_DOCUMENT", Severity.MEDIUM),
}


class _Narrative(BaseModel):
    narrative: str


def docs_by_type(state: dict) -> dict[str, list[StoredDocument]]:
    cls = {c.doc_id: c.doc_type for c in state["intake"].classifications}
    out: dict[str, list[StoredDocument]] = {}
    for d in state.get("documents", []):
        out.setdefault(cls.get(d.doc_id, "UNKNOWN"), []).append(d)
    return out


def _files(docs: list[StoredDocument], names: list[str]) -> list[str]:
    return [d.doc_id for d in docs if d.filename in names]


def compute(state: dict, core: dict | None) -> tuple[IntelligenceMetrics, list[CrossCheckFlag], dict]:
    docs = state.get("documents", [])
    consts = load_rules()["constants"]
    m, evidence, issues = dossier.compute(docs_by_type(state), docs, consts, get_settings().today())
    flags: list[CrossCheckFlag] = []
    seen = set()
    for i in issues:
        if i["code"] not in R3_FLAGS:
            continue
        rule, sev = R3_FLAGS[i["code"]]
        files = sorted({f for v in (i.get("evidence") or {}).values() for f in v})
        key = (rule, i["message"])
        if key in seen:
            continue
        seen.add(key)
        flags.append(CrossCheckFlag(rule=rule, severity=sev, detail=i["message"][:300],
                                    evidence_doc_ids=_files(docs, files) if files else []))

    v = m.get("gst_vs_bank_q4_pct")
    if v is not None and abs(v) > 10:
        flags.append(CrossCheckFlag(rule="GST_VS_BANK", severity=Severity.HIGH if abs(v) > 20 else Severity.MEDIUM,
                                    detail=f"GST Q4 turnover (grossed up for GST) differs from Jan-Mar bank credits by {num(v)}%",
                                    evidence_doc_ids=evidence.get("gst_vs_bank_q4_pct", [])))
    v2 = m.get("itr_vs_gst_pct")
    if v2 is not None and abs(v2) > 5:
        flags.append(CrossCheckFlag(rule="ITR_VS_GST", severity=Severity.MEDIUM,
                                    detail=f"latest ITR turnover differs from FY GST turnover by {num(v2)}%",
                                    evidence_doc_ids=evidence.get("itr_turnover_latest", []) + evidence.get("gst_turnover_fy", [])))
    for d in docs:
        if d.injection_suspected:
            flags.append(CrossCheckFlag(rule="PROMPT_INJECTION", severity=Severity.HIGH,
                                        detail=f"{d.filename} contains instruction-like text "
                                               f"({len(d.injection_matches)} match(es)); removed from all model input",
                                        evidence_doc_ids=[d.doc_id]))
        if d.needs_human_review:
            flags.append(CrossCheckFlag(rule="UNREADABLE_DOCUMENT", severity=Severity.MEDIUM,
                                        detail=f"{d.filename} could not be read reliably", evidence_doc_ids=[d.doc_id]))

    extra: dict = {"evidence": evidence, "r3_issue_codes": sorted({i["code"] for i in issues})}
    if core:
        m["relationship_years"] = core.get("relationship_years")
        accts = core.get("accounts") or []
        if accts:
            m["avg_balance_12m_core"] = float(sum(a.get("avg_balance_12m", 0) for a in accts))
        m["kyc_status"] = (core.get("kyc") or {}).get("status")
        if m["kyc_status"] and m["kyc_status"] != "verified":
            flags.append(CrossCheckFlag(rule="KYC_NOT_CURRENT", severity=Severity.MEDIUM,
                                        detail=f"core banking KYC status is '{m['kyc_status']}'"))
    return IntelligenceMetrics(**m), flags, extra


def _template_narrative(m: IntelligenceMetrics, flags: list[CrossCheckFlag]) -> str:
    parts = []
    if m.bank_credits_total is not None:
        parts.append(f"Bank credits over {m.bank_months_covered} months total {inr(m.bank_credits_total)} "
                     f"(annualised {inr(m.annual_bank_credits)}), average closing balance {inr(m.avg_closing_balance)}, "
                     f"{m.cheque_returns} cheque return(s).")
    if m.gst_turnover_fy is not None:
        parts.append(f"GST returns show {inr(m.gst_turnover_fy)} turnover across {m.gst_quarters_filed} quarters.")
    if m.itr_turnover_latest is not None:
        parts.append(f"The latest ITR reports turnover of {inr(m.itr_turnover_latest)}.")
    hi = [f for f in flags if f.severity == Severity.HIGH]
    parts.append(f"{len(flags)} cross-check flag(s), {len(hi)} high severity." if flags else "No cross-check flags.")
    return " ".join(parts)


def run(state: dict) -> dict:
    ref = state["application_ref"]
    cust = state["application"].customer_id
    tb = ToolBox("doc_intel", state.get("tool_calls"))
    acc = tb.call("core_banking_accounts", cust)
    kyc = tb.call("core_banking_kyc", cust)
    core = None
    errors = []
    if acc.ok:
        core = {k: v for k, v in acc.json.items() if k != "business_name"}
        core["kyc"] = kyc.json if kyc.ok else None
    else:
        errors.append(f"core banking unavailable: {acc.error_type} {acc.message[:80]}")
    if not kyc.ok:
        errors.append(f"core banking KYC lookup unavailable: {kyc.error_type}")

    metrics, flags, extra = compute(state, core)
    facts_for_llm = {k: v for k, v in metrics.model_dump().items() if v not in (None, [], {})}
    template = _template_narrative(metrics, flags)
    res = llm.structured("doc_intel_narrative",
                         {"metrics": facts_for_llm,
                          "flags": [f"{f.severity.value}: {f.rule} - {f.detail}" for f in flags]},
                         _Narrative, fallback=lambda: _Narrative(narrative=template))
    narrative = res.output.narrative
    guards = []
    allowed = numbers_in(str(facts_for_llm) + " " + " ".join(f.detail for f in flags) + " " + template)
    invented = numbers_in(narrative) - allowed
    if invented or fairness.check_text(narrative):
        guards.append(GuardrailResult(name="grounding", stage="doc_intel", passed=False, action="regenerated",
                                      detail=f"narrative replaced (numbers not in metrics: {sorted(invented)[:5]})"))
        narrative = template
    result = IntelligenceResult(metrics=metrics, flags=flags, core_banking=(core or {}) | {"_derived": extra},
                                narrative=narrative)
    ev = [audit.event(ref, "doc_intel", "compute_metrics", tool="core_banking_accounts",
                      model=res.model, prompt_version=res.prompt_version, tokens=res.tokens,
                      latency_ms=res.latency_ms, outputs=result,
                      detail=f"{len(flags)} flags ({sum(f.severity == Severity.HIGH for f in flags)} high); "
                             f"R3 validation codes {extra['r3_issue_codes'] or 'none'}; "
                             f"core banking {'ok' if core else 'unavailable'}")]
    return {"intelligence": result, "tool_calls": tb.counts, "audit_log": ev, "errors": errors,
            "guardrails": guards, "llm_tokens": state.get("llm_tokens", 0) + res.tokens}
