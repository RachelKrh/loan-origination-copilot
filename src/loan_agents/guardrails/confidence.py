"""Confidence routing: a case the system is not sure about goes to a person, with the reasons.

The score is the LOWEST of several component confidences, each computed in code from recorded values:
  classification  lowest confidence of any document classified (rules or LLM)
  ocr             lowest OCR confidence of any scanned file
  citations       share of non-PASS policy findings with a verified clause citation
  score           1.0 when the risk score is SCORED, 0.0 when UNAVAILABLE (never estimated)
  memo            groundedness of the credit memo (share of memo items with no grounding issue)

route = LOW_CONFIDENCE when score < confidence_threshold (config/operations.yaml), otherwise STANDARD.
Routing never decides anything: the underwriter gate still applies to every case. A LOW_CONFIDENCE case
must carry a written justification to be approved (see agents/human.py), and the reasons are shown to
the underwriter at the gate.

This is a rule-based minimum, not a calibrated probability. The threshold is a bank setting to be
confirmed with the CRO (ADR-0009).
"""
from __future__ import annotations

import logging

from loan_agents.audit import logger as audit
from loan_agents.common.models import GuardrailResult, RuleStatus
from loan_agents.common.ops_config import confidence_threshold
from loan_agents.guardrails import grounding

log = logging.getLogger("loan_agents.routing")


def assess(state: dict) -> dict:
    thr = confidence_threshold()
    reasons: list[str] = []
    parts: dict[str, float] = {}

    intake = state.get("intake")
    classified = [c for c in (intake.classifications if intake else []) if c.doc_type != "UNKNOWN"]
    parts["classification"] = min((c.confidence for c in classified), default=1.0)
    for c in classified:
        if c.confidence < thr:
            reasons.append(f"{c.doc_id} classified as {c.doc_type} with confidence {c.confidence:.2f}")

    scanned = [d for d in state.get("documents") or [] if d.ocr_confidence is not None]
    parts["ocr"] = min((d.ocr_confidence for d in scanned), default=1.0)
    for d in scanned:
        if d.ocr_confidence < thr:
            reasons.append(f"{d.filename} OCR confidence {d.ocr_confidence:.2f}")

    pol = state.get("policy")
    non_pass = [f for f in (pol.findings if pol else []) if f.status != RuleStatus.PASS]
    unverified = [f for f in non_pass if not f.citation_verified]
    parts["citations"] = 1 - len(unverified) / len(non_pass) if non_pass else 1.0
    if unverified:
        reasons.append(f"{len(unverified)} of {len(non_pass)} policy finding(s) lack a verified clause citation")

    sc = state.get("scorecard")
    scored = bool(sc and sc.status == "SCORED")
    parts["score"] = 1.0 if scored else 0.0
    if not scored:
        reasons.append("risk score unavailable")

    memo = state.get("credit_memo")
    g = grounding.groundedness(memo) if memo else {"pct": 100.0, "ungrounded": 0, "total": 0}
    parts["memo"] = g["pct"] / 100
    if g["ungrounded"]:
        reasons.append(f"{g['ungrounded']} of {g['total']} memo item(s) failed the grounding check")

    score = round(min(parts.values()), 2)
    route = "LOW_CONFIDENCE" if score < thr else "STANDARD"
    return {"route": route, "score": score, "threshold": thr, "reasons": reasons if route == "LOW_CONFIDENCE" else [],
            "components": {k: round(v, 2) for k, v in parts.items()}}


def run(state: dict) -> dict:
    ref = state["application_ref"]
    r = assess(state)
    low = r["route"] == "LOW_CONFIDENCE"
    log.log(logging.WARNING if low else logging.INFO,
            "case routed to a person for low confidence" if low else "confidence above threshold",
            extra={"event": "routing", "application_ref": ref, "route": r["route"], "score": r["score"],
                   "reasons": r["reasons"]})
    ev = audit.event(ref, "orchestrator", "confidence_routing", status="low_confidence" if low else "ok",
                     detail=f"{r['route']} (score {r['score']:.2f} vs threshold {r['threshold']:.2f})"
                            + (f"; reasons: {'; '.join(r['reasons'])}" if low else ""))
    return {"routing": r, "audit_log": [ev],
            "guardrails": [GuardrailResult(name="confidence_routing", stage="confidence", passed=not low,
                                           action="flagged" if low else "none",
                                           detail="; ".join(r["reasons"]) if low else
                                           f"score {r['score']:.2f} >= {r['threshold']:.2f}")]}
