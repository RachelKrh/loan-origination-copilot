"""Output guardrail for the credit memo: grounding, score consistency and clause mapping.

Checks (all in code):
  1. every memo item cites at least one fact_id, and every fact_id exists;
  2. every number written in the memo appears in the value of some fact (no invented figures);
  3. any score mentioned equals the score in state; UNAVAILABLE score is never given a number;
  4. every policy deviation / rejection reason carries a clause_id that exists in the policy
     index AND was verified for that finding;
  5. the memo's recommendation equals the rules-engine recommendation (LLM cannot change it).
"""
from __future__ import annotations

import re

from loan_agents.common.models import CreditMemo, Fact, MemoItem, PolicyResult, ScorecardResult

_NUM = re.compile(r"(?<![A-Za-z_#])(\d[\d,]*(?:\.\d+)?)")
# Small structural numbers that need no fact (list numbering, "12 months", "2 years").
_FREE = {"1", "2", "3", "6", "12", "24"}


def _norm(n: str) -> str:
    n = n.replace(",", "")
    if "." in n:
        n = n.rstrip("0").rstrip(".")
    return n


def numbers_in(text: str) -> set[str]:
    return {_norm(m.group(1)) for m in _NUM.finditer(text or "")}


def _items(memo: CreditMemo) -> list[tuple[str, MemoItem]]:
    out = [("summary", memo.summary)]
    out += [(f"strength[{i}]", x) for i, x in enumerate(memo.strengths)]
    out += [(f"risk[{i}]", x) for i, x in enumerate(memo.risks)]
    out += [(f"reason[{i}]", x) for i, x in enumerate(memo.recommendation.reasons)]
    return out


def check_memo(memo: CreditMemo, facts: list[Fact], policy: PolicyResult,
               scorecard: ScorecardResult | None, known_clause_ids: set[str]) -> list[str]:
    errors: list[str] = []
    by_id = {f.fact_id: f for f in facts}
    fact_numbers: set[str] = set()
    for f in facts:
        fact_numbers |= numbers_in(f.value)

    for where, item in _items(memo):
        if not item.fact_ids:
            errors.append(f"{where}: no fact_ids cited")
        bad = [fid for fid in item.fact_ids if fid not in by_id]
        if bad:
            errors.append(f"{where}: unknown fact_ids {bad}")
        for n in numbers_in(item.text) - fact_numbers - _FREE:
            errors.append(f"{where}: number {n} not found in any fact")

    # score consistency
    all_text = " ".join(i.text for _, i in _items(memo))
    # only risk-score wording; bureau scores are separate facts checked by the number rule above
    for m in re.finditer(r"\b(?:risk\s+score|scorecard(?:\s+score)?|credit\s+score)\D{0,30}?(\d{3})\b",
                         all_text, re.IGNORECASE):
        val = int(m.group(1))
        if scorecard is None or scorecard.status != "SCORED":
            errors.append(f"memo states a score ({val}) but score is UNAVAILABLE")
        elif 300 <= val <= 900 and val != scorecard.score:
            errors.append(f"memo score {val} != scorecard score {scorecard.score}")
    expected_status = scorecard.status if scorecard else "UNAVAILABLE"
    if memo.score_status != expected_status:
        errors.append(f"score_status {memo.score_status} != {expected_status}")

    # clause mapping
    verified = {f.clause_id for f in policy.findings if f.citation_verified and f.clause_id}
    for i, d in enumerate(memo.policy_deviations):
        if not d.clause_id:
            errors.append(f"deviation[{i}] {d.rule_id}: no clause_id")
        elif d.clause_id not in known_clause_ids:
            errors.append(f"deviation[{i}] {d.rule_id}: clause {d.clause_id} not in policy index")
        elif d.clause_id not in verified:
            errors.append(f"deviation[{i}] {d.rule_id}: clause {d.clause_id} citation not verified")

    if memo.recommendation.decision != policy.recommendation:
        errors.append(f"memo recommendation {memo.recommendation.decision.value} != "
                      f"rules recommendation {policy.recommendation.value}")
    return errors


NO_DECISION_TERMS = re.compile(
    r"\b(approv\w*|reject\w*|declin\w*|sanction\w*|eligib\w*|ineligib\w*|credit decision|"
    r"risk score|score|turned down)\b", re.IGNORECASE)


def customer_message_violations(text: str) -> list[str]:
    """Applicant-facing drafts may only request documents, never hint at a credit decision."""
    return sorted({m.group(0).lower() for m in NO_DECISION_TERMS.finditer(text or "")})


_ITEM = re.compile(r"^(summary|strength\[\d+\]|risk\[\d+\]|reason\[\d+\]|deviation\[\d+\])")


def groundedness(memo: CreditMemo) -> dict:
    """Share of memo items with no grounding issue left on the final memo.

    Items: the summary, each strength, risk, recommendation reason and policy deviation. An item is
    ungrounded when memo.grounding_errors still names it (for example "risk[1]: no fact_ids cited").
    Memo-level notes (score unavailable, a removed prohibited term) are not counted against one item.
    """
    total = 1 + len(memo.strengths) + len(memo.risks) + len(memo.recommendation.reasons) + len(memo.policy_deviations)
    bad = {m.group(1) for e in memo.grounding_errors if (m := _ITEM.match(e))}
    ungrounded = min(len(bad), total)
    pct = round(100 * (total - ungrounded) / total, 1) if total else 100.0
    return {"total": total, "ungrounded": ungrounded, "pct": pct}
