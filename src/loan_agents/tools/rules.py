"""Policy rules engine. Deterministic eligibility and exposure checks, each tied to a clause ID.

The LLM never decides PASS/FAIL; it only explains findings produced here.
"""
from __future__ import annotations

import operator
from functools import lru_cache

import yaml

from loan_agents.common.models import (
    PolicyFinding, Recommendation, RuleSeverity, RuleStatus,
)
from loan_agents.common.settings import CONFIG_DIR

OPS = {"le": operator.le, "lt": operator.lt, "ge": operator.ge, "gt": operator.gt,
       "eq": operator.eq, "ne": operator.ne}


@lru_cache
def load_rules() -> dict:
    return yaml.safe_load((CONFIG_DIR / "policy_rules.yaml").read_text())


def assessed_limit(itr_turnover: float | None, gst_turnover: float | None) -> float | None:
    """Turnover method (manual section 6.1): 20% of evidenced annual turnover. The latest ITR turnover is
    used, capped at 125% of the FY GST turnover; GST turnover alone if there is no ITR."""
    c = load_rules()["constants"]
    base = itr_turnover or gst_turnover
    if not base:
        return None
    if itr_turnover and gst_turnover:
        base = min(itr_turnover, gst_turnover * c["turnover_headroom"])
    return round(base * c["turnover_method_pct"], 0)


def evaluate(facts: dict) -> list[PolicyFinding]:
    findings = []
    for r in load_rules()["rules"]:
        actual = facts.get(r["metric"])
        sev = RuleSeverity(r["severity"])
        thr = r.get("threshold")
        if actual is None:
            status = RuleStatus.PASS if r.get("on_missing") == "pass" else RuleStatus.NOT_EVALUABLE
        elif r["op"] == "is_true":
            status = RuleStatus.PASS if actual is True else RuleStatus.FAIL
            thr = True
        elif r["op"] == "is_false":
            status = RuleStatus.PASS if actual is False else RuleStatus.FAIL
            thr = False
        else:
            status = RuleStatus.PASS if OPS[r["op"]](actual, thr) else RuleStatus.FAIL
        if status == RuleStatus.FAIL and sev == RuleSeverity.REFER:
            status = RuleStatus.REFER
        findings.append(PolicyFinding(
            rule_id=r["rule_id"], description=r["description"], status=status, severity=sev,
            actual=actual, threshold=thr, clause_ref=r["clause_id"], clause_id=r["clause_id"],
            policy_version=load_rules()["manual_version"], query=r.get("query", ""),
        ))
    return findings


def recommend(findings: list[PolicyFinding]) -> Recommendation:
    """Code decides the recommendation. A finding whose citation is not verified cannot be a
    rejection reason (curveball): an unverified hard_reject becomes REFER."""
    if any(f.status == RuleStatus.FAIL and f.severity == RuleSeverity.HARD_REJECT and f.citation_verified
           for f in findings):
        return Recommendation.REJECT
    if any(f.severity != RuleSeverity.INFO and
           (f.status in (RuleStatus.REFER, RuleStatus.NOT_EVALUABLE) or
            (f.status == RuleStatus.FAIL and not f.citation_verified))
           for f in findings):
        return Recommendation.REFER
    return Recommendation.ELIGIBLE
