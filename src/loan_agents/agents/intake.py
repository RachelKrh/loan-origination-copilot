"""Intake agent: classify documents, compare to the checklist (code), draft a document request.

LLM role: classify documents the keyword rules cannot, and word the applicant request.
Code role: the checklist comparison, sufficiency (months / quarters / years covered), the constitution
(from the entity document) and the gap decision. An incomplete file is never analysed or scored.
"""
from __future__ import annotations

from functools import lru_cache

import yaml
from pydantic import BaseModel, Field

from loan_agents import llm
from loan_agents.audit import logger as audit
from loan_agents.common.models import (
    ChecklistItemResult, ChecklistStatus, Constitution, DocClassification, GuardrailResult, IntakeResult,
    StoredDocument,
)
from loan_agents.common.settings import CONFIG_DIR
from loan_agents.extraction.dossier import ay_of, longest_run, month_of, quarter_of
from loan_agents.guardrails import injection
from loan_agents.guardrails.grounding import customer_message_violations


@lru_cache
def doc_config() -> dict:
    return yaml.safe_load((CONFIG_DIR / "doc_types.yaml").read_text())


class _LLMClass(BaseModel):
    doc_type: str
    confidence: float = Field(ge=0, le=1)
    reasoning: str = ""


class _LLMRequest(BaseModel):
    message: str


def keyword_hits(doc: StoredDocument) -> dict[str, list[str]]:
    """Matched keywords per document type (only types that reach their min_hits)."""
    text = (doc.filename + "\n" + doc.text).lower()
    out = {}
    for key, spec in doc_config()["doc_types"].items():
        hits = [kw for kw in spec["keywords"] if kw in text]
        if len(hits) >= spec["min_hits"]:
            out[key] = hits
    return out


def classify_by_rules(doc: StoredDocument) -> tuple[str, float]:
    best, best_score = "UNKNOWN", 0.0
    for key, hits in keyword_hits(doc).items():
        score = len(hits) / len(doc_config()["doc_types"][key]["keywords"])
        if score > best_score:
            best, best_score = key, score
    return best, round(min(1.0, 0.6 + best_score * 0.4), 2) if best != "UNKNOWN" else 0.0


def classify(doc: StoredDocument) -> tuple[DocClassification, dict | None]:
    """Returns the classification and, if the LLM was used, audit info."""
    period = month_of(doc) or quarter_of(doc) or ay_of(doc)
    if doc.needs_human_review and not doc.text.strip():
        return DocClassification(doc_id=doc.doc_id, doc_type="UNKNOWN", confidence=0.0,
                                 reasoning="unreadable (no text layer, OCR unavailable or low confidence)",
                                 needs_human_review=True, method="unreadable"), None
    types = doc_config()["doc_types"]
    res = llm.structured(
        "intake_classify",
        {"doc_types": {k: v["label"] for k, v in types.items()}, "filename": doc.filename,
         "text": injection.neutralise(doc.text)[:2500]},
        _LLMClass,
        fallback=lambda: _LLMClass(doc_type="UNKNOWN", confidence=0.0, reasoning="language model unavailable"),
    )
    info = {"model": res.model, "prompt_version": res.prompt_version, "tokens": res.tokens,
            "latency_ms": res.latency_ms}
    used_llm = res.model != llm.OFFLINE_MODEL
    if used_llm:
        out: _LLMClass = res.output
        dtype = out.doc_type if out.doc_type in types else "UNKNOWN"
        review = dtype == "UNKNOWN" or out.confidence < 0.7
        return (DocClassification(doc_id=doc.doc_id, doc_type=dtype, confidence=out.confidence,
                                  reasoning=out.reasoning[:300], needs_human_review=review,
                                  method="llm", evidence=[res.model, res.prompt_version]), info)
    # Degraded mode only (no model reachable): the keyword rules classify what they can, the rest goes to review.
    dtype, conf = classify_by_rules(doc)
    if dtype != "UNKNOWN":
        hits = keyword_hits(doc)[dtype]
        total = len(doc_config()["doc_types"][dtype]["keywords"])
        reason = f"model unavailable; keyword fallback matched {len(hits)} of {total} keywords for '{dtype}'"
        if period:
            reason += f"; period {period}"
        return DocClassification(doc_id=doc.doc_id, doc_type=dtype, confidence=conf, reasoning=reason,
                                 needs_human_review=conf < 0.7, method="rules", evidence=hits), info
    return DocClassification(doc_id=doc.doc_id, doc_type="UNKNOWN", confidence=0.0,
                             reasoning="model unavailable and keyword fallback could not classify; needs human review",
                             needs_human_review=True, method="unclassified"), info


def constitution(classes: dict[str, DocClassification], business_name: str) -> Constitution | None:
    m = doc_config()["constitution_from"]
    for c in classes.values():
        if c.doc_type in m:
            return Constitution(m[c.doc_type])
    n = business_name.lower()  # fallback when the entity document is missing
    if n.endswith(" llp"):
        return Constitution.LLP
    if "private limited" in n or n.endswith(" ltd"):
        return Constitution.PVT_LTD
    return None


def checklist(const: Constitution | None, docs: list[StoredDocument],
              classes: dict[str, DocClassification]) -> list[ChecklistItemResult]:
    cfg = doc_config()["checklist"]
    items = cfg["common"] + (cfg.get(const.value if const else "unknown") or [])
    by_id = {d.doc_id: d for d in docs}
    results = []
    for it in items:
        matched = [c.doc_id for c in classes.values() if c.doc_type == it["doc_type"]]
        if not matched:
            results.append(ChecklistItemResult(item_id=it["item_id"], label=it["label"], mandatory=it["mandatory"],
                                               status=ChecklistStatus.MISSING, detail="not provided"))
            continue
        status, detail = ChecklistStatus.PRESENT, f"{len(matched)} file(s)"
        mdocs = [by_id[i] for i in matched]
        if "min_months" in it:
            months = [m for d in mdocs if (m := month_of(d))]
            run = longest_run(months)
            if len(run) < it["min_months"]:
                have = sorted(set(months))
                status = ChecklistStatus.INSUFFICIENT
                detail = (f"{len(run)} consecutive month(s) ({', '.join(have)}); {it['min_months']} required"
                          if have else "statement periods could not be read")
            else:
                detail = f"{len(run)} consecutive months ({run[0]} to {run[-1]})"
        if "min_quarters" in it:
            qs = sorted({q for d in mdocs if (q := quarter_of(d))})
            fy = max((q[:9] for q in qs), default=None)
            cur = [q for q in qs if q.startswith(fy)] if fy else []
            if len(cur) < it["min_quarters"]:
                missing = sorted({f"{fy}-Q{i}" for i in range(1, 5)} - set(cur)) if fy else []
                status = ChecklistStatus.INSUFFICIENT
                detail = f"{len(cur)} of {it['min_quarters']} quarters" + (f"; missing {', '.join(missing)}" if missing else "")
            else:
                detail = f"{len(cur)} quarters of {fy}"
        if "min_years" in it:
            ays = sorted({a for d in mdocs if (a := ay_of(d))})
            if len(ays) < it["min_years"]:
                status = ChecklistStatus.INSUFFICIENT
                detail = f"{len(ays)} year(s) provided; {it['min_years']} required"
            else:
                detail = ", ".join(ays)
        results.append(ChecklistItemResult(item_id=it["item_id"], label=it["label"], mandatory=it["mandatory"],
                                           status=status, matched_doc_ids=matched, detail=detail))
    return results


def _template_request(ref: str, gaps: list[ChecklistItemResult]) -> str:
    lines = ["Dear Applicant,", "",
             f"Thank you for your working capital application (ref {ref}). To continue processing it, "
             "please share the following documents:", ""]
    for i, g in enumerate(gaps, 1):
        need = g.label + (f" ({g.detail})" if g.status == ChecklistStatus.INSUFFICIENT else "")
        lines.append(f"{i}. {need}")
    lines += ["", "You can upload them through your relationship manager.", "", "Regards,",
              "Northbridge Bank SME Credit Operations"]
    return "\n".join(lines)


def run(state: dict) -> dict:
    ref = state["application_ref"]
    app = state["application"]
    docs: list[StoredDocument] = state.get("documents", [])
    events, guards = [], []

    classes: dict[str, DocClassification] = {}
    for d in docs:
        c, info = classify(d)
        classes[d.doc_id] = c
        if info:
            events.append(audit.event(ref, "intake", "classify_llm", detail=f"{d.filename} -> {c.doc_type}",
                                      inputs=d.doc_id, outputs=c, **info))
    unreadable = [c for c in classes.values() if c.needs_human_review]
    const = constitution(classes, app.business_name)
    app = app.model_copy(update={"constitution": const})

    items = checklist(const, docs, classes)
    gaps = [i for i in items if i.mandatory and i.status != ChecklistStatus.PRESENT]
    draft = None
    if gaps:
        res = llm.structured(
            "intake_request",
            {"application_ref": ref,
             "gaps": "\n".join(f"- {g.label}: {g.status.value} ({g.detail})" for g in gaps)},
            _LLMRequest, fallback=lambda: _LLMRequest(message=_template_request(ref, gaps)))
        draft = res.output.message
        bad = customer_message_violations(draft)
        if bad:  # never hint at a credit decision to the customer
            draft = _template_request(ref, gaps)
            guards.append(GuardrailResult(name="no_decision_to_customer", stage="intake", passed=False,
                                          action="regenerated", detail=f"terms removed: {bad}"))
        else:
            guards.append(GuardrailResult(name="no_decision_to_customer", stage="intake", passed=True))
        events.append(audit.event(ref, "intake", "draft_applicant_request", model=res.model,
                                  prompt_version=res.prompt_version, tokens=res.tokens,
                                  latency_ms=res.latency_ms, outputs=draft,
                                  detail=f"{len(gaps)} gap(s): " + ", ".join(g.item_id for g in gaps)))

    result = IntakeResult(classifications=list(classes.values()), checklist=items,
                          has_blocking_gaps=bool(gaps), applicant_request_draft=draft)
    events.append(audit.event(ref, "intake", "checklist", outputs=result,
                              detail=f"round {state.get('round', 1)}: {len(docs)} docs, constitution "
                                     f"{const.value if const else 'unknown'}, {len(gaps)} gaps, "
                                     f"{len(unreadable)} need human review"))
    update = {"intake": result, "application": app, "audit_log": events, "guardrails": guards}
    if gaps:
        update |= {"status": "AWAITING_APPLICANT",
                   "status_reason": "documents incomplete; applicant request drafted for staff review"}
    return update
