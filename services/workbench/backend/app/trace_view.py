"""Agent trace: the output of every stage, in order, read from the LangGraph checkpoints (service.trace) and
shaped into generic summary / tables / text blocks that the React "Agent trace" tab renders."""
from __future__ import annotations

from typing import Any

from loan_agents import service
from loan_agents.common.fmt import inr, num

WAITING = {"human_gate": "Waiting for the underwriter's decision.",
           "await_applicant": "Waiting for staff to send the request and upload the applicant's documents.",
           "await_ops": "Waiting for the LOS write to be retried."}


def _s(v) -> str:
    if v is None:
        return "-"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float) and abs(v) >= 100_000:
        return inr(v)
    if isinstance(v, (int, float)):
        return num(v)
    if isinstance(v, dict):
        return ", ".join(f"{k} {_s(x)}" for k, x in v.items())
    return str(v)


def _table(title: str, columns: list[str], rows: list[list]) -> dict:
    return {"title": title, "columns": columns, "rows": [[_s(x) for x in r] for r in rows]}


def _raw(outputs: dict) -> dict:
    out = {}
    for k, v in outputs.items():
        if k == "documents":
            out[k] = [d.model_dump(mode="json", exclude={"text", "tables", "fields"}) for d in v]
        elif hasattr(v, "model_dump"):
            out[k] = v.model_dump(mode="json")
        elif isinstance(v, list):
            out[k] = [x.model_dump(mode="json") if hasattr(x, "model_dump") else x for x in v]
        else:
            out[k] = v
    return out


def _stage(r: service.StageRun, names: dict[str, str]) -> dict[str, Any]:
    o = r.outputs
    summary: list[dict] = []
    tables: list[dict] = []
    text: list[dict] = []
    if r.node == "load":
        if a := o.get("application"):
            summary += [{"label": k, "value": _s(v)} for k, v in
                        (("Application", a.application_ref), ("Customer", a.customer_id), ("Business", a.business_name),
                         ("Requested", a.requested_amount), ("Tenor (months)", a.tenor_months))]
        docs = o.get("documents") or []
        tables.append(_table(f"{len(docs)} document(s) ingested by the Document Store (text extracted, PII masked, "
                             "injection checked, fields extracted in code)",
                             ["file", "method", "pages", "PII masked", "injection", "fields extracted"],
                             [[d.filename, d.extraction_method.value, d.pages, d.pii_masked or "none",
                               "suspected" if d.injection_suspected else "clean", len(d.fields)] for d in docs]))
    elif r.node == "intake" and (it := o.get("intake")):
        tables.append(_table("How each document was classified", ["file", "classified as", "method", "confidence",
                                                                   "evidence", "reasoning"],
                             [[names.get(c.doc_id, c.doc_id), c.doc_type, c.method, c.confidence, ", ".join(c.evidence),
                               c.reasoning] for c in it.classifications]))
        tables.append(_table("Checklist (computed in code)", ["item", "status", "detail", "files"],
                             [[c.label, c.status.value, c.detail, len(c.matched_doc_ids)] for c in it.checklist]))
        if a := o.get("application"):
            summary.append({"label": "Constitution (from the KYC documents)", "value": _s(a.constitution.value if a.constitution else None)})
        summary.append({"label": "Blocking gaps", "value": "yes: the file stops here, it is not analysed or scored"
                        if it.has_blocking_gaps else "none: continues to Document Intelligence"})
        if it.applicant_request_draft:
            text.append({"title": "Drafted applicant request (reviewed and sent by staff)", "body": it.applicant_request_draft})
    elif r.node == "await_applicant":
        new = [d for d in (o.get("documents") or []) if d.round == r.round]
        tables.append(_table(f"Round {r.round}: {len(new)} new document(s) received", ["file", "method", "PII masked"],
                             [[d.filename, d.extraction_method.value, d.pii_masked or "none"] for d in new]))
    elif r.node == "doc_intel" and (intel := o.get("intelligence")):
        m = intel.metrics.model_dump()
        tables.append(_table("Metrics computed by code", ["metric", "value"],
                             [[k, v] for k, v in m.items() if v not in (None, [], {})]))
        tables.append(_table(f"Cross-document flags ({len(intel.flags)})", ["severity", "rule", "detail", "evidence"],
                             [[f.severity.value, f.rule, f.detail, ", ".join(names.get(i, i) for i in f.evidence_doc_ids)]
                              for f in intel.flags]))
        codes = (intel.core_banking or {}).get("_derived", {}).get("r3_issue_codes")
        summary.append({"label": "R3 validators raised", "value": ", ".join(codes) if codes else "nothing"})
        text.append({"title": "Narrative (LLM, checked for invented numbers)", "body": intel.narrative})
    elif r.node == "policy" and (p := o.get("policy")):
        summary += [{"label": "Recommendation (rules engine)", "value": p.recommendation.value},
                    {"label": "Assessed limit (turnover method)", "value": _s(p.assessed_limit)},
                    {"label": "Policy retriever", "value": p.retriever},
                    {"label": "Bureau", "value": _s({k: v for k, v in (p.bureau or {}).items() if k != "customer_id"})}]
        tables.append(_table("Rules (code) and their clauses (RAG)", ["rule", "status", "actual", "threshold", "clause",
                                                                       "page", "verified", "quoted policy sentence"],
                             [[f.rule_id, f.status.value, f.actual, f.threshold, f"§{f.clause_id}", f.page,
                               f.citation_verified, f.quoted_text] for f in p.findings]))
    elif r.node == "scorecard" and (sc := o.get("scorecard")):
        if sc.status == "SCORED":
            summary += [{"label": "Score", "value": f"{sc.score} ({sc.risk_band})"},
                        {"label": "Scorecard version", "value": sc.scorecard_version},
                        {"label": "Input hash", "value": sc.input_hash}]
            tables.append(_table("Reason codes", ["code", "reason", "points"],
                                 [[x.code, x.description, x.points] for x in sc.reason_codes]))
        else:
            summary.append({"label": "UNAVAILABLE", "value": f"{sc.error.type.value} after {sc.error.attempts} attempt(s), "
                                                             f"{sc.error.elapsed_ms} ms: {sc.error.message}"})
        tables.append(_table("The eight inputs sent (nothing else can be sent)", ["input", "value"],
                             [[k, v] for k, v in sc.features.items()]))
    elif r.node == "memo" and (m := o.get("credit_memo")):
        summary += [{"label": "Memo", "value": f"v{m.version} {m.status}"},
                    {"label": "Recommendation", "value": m.recommendation.decision.value},
                    {"label": "Score status", "value": m.score_status}]
        text.append({"title": "Summary", "body": m.summary.text})
        for e in m.grounding_errors:
            text.append({"title": "Guardrail note", "body": e})
    elif r.node == "human_gate":
        if d := o.get("human_decision"):
            summary += [{"label": "Decision", "value": f"{d.decision.value} by {d.approver_id} ({d.approver_role})"},
                        {"label": "Override", "value": _s(d.is_override)},
                        {"label": "Rejection reasons", "value": ", ".join(f"{a} (§{b})" for a, b in
                                                                          zip(d.reason_codes, d.reason_clause_ids)) or "-"},
                        {"label": "Approval token", "value": f"{d.approval_token[:4]}…{d.approval_token[-4:]}"
                         if d.approval_token else "not issued"}]
        elif o.get("status_reason"):
            summary.append({"label": "Blocked", "value": o["status_reason"]})
    elif r.node == "action" and (lr := o.get("los_result")):
        summary += [{"label": "LOS", "value": lr.status}, {"label": "Read-back verified", "value": _s(lr.verified)},
                    {"label": "Idempotency key", "value": lr.idempotency_key}] + \
                   ([{"label": "Error", "value": lr.error}] if lr.error else [])
    for e in o.get("errors", []):
        text.append({"title": "Error", "body": e})
    status = r.events[-1].status if r.events else ("error" if o.get("errors") else "ok")
    if r.node == "human_gate" and "human_decision" not in o:
        status = "blocked"
    return {"index": r.index, "node": r.node, "label": r.label, "round": r.round or 1, "latency_ms": r.latency_ms,
            "pending": False, "status": status, "summary": summary, "tables": tables, "text": text,
            "guardrails": [{"name": g.name, "passed": g.passed, "action": g.action, "detail": g.detail} for g in r.guardrails],
            "tools": [{"step": e.step, "model": e.model, "prompt": e.prompt_version, "tool": e.tool, "tokens": e.tokens,
                       "status": e.status} for e in r.events if e.model or e.tool or e.prompt_version],
            "raw": _raw(o)}


def trace(app_id: str) -> list[dict]:
    v = service.view(app_id)
    if not v.exists:
        return []
    names = {d.doc_id: d.filename for d in v.values.get("documents", [])}
    out = []
    for r in service.trace(app_id):
        if r.pending:
            out.append({"index": r.index, "node": r.node, "label": r.label, "round": r.round or 1, "latency_ms": None,
                        "pending": True, "status": "waiting", "summary": [{"label": "Waiting", "value": WAITING.get(r.node, "Waiting.")}],
                        "tables": [], "text": [], "guardrails": [], "tools": [], "raw": {}})
        else:
            out.append(_stage(r, names))
    return out
