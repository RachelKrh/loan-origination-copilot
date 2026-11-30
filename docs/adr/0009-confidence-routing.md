# ADR 0009: Low-confidence cases go to a person; the score is the lowest component

**Status:** accepted for the demo · **Date:** 2026-11-30 · **Owner:** R4 (routing), R5 (alerting). The threshold is a
bank setting to be confirmed by the CRO.

**Context.** The brief requires that "low-confidence cases are routed to a human with a summary". Until now, every
case reached the underwriter gate in the same way, with no visible sign of uncertainty. A scorecard outage, a
weakly classified document, an unverified citation or an ungrounded memo item looked the same as a clean file.

**Options considered.**
1. Ask the language model for a confidence number. Rejected: the model's self-rating is not calibrated, and the
   brief says the model must not produce scores.
2. Average the components. Rejected: one serious failure can hide inside a good average.
3. **Chosen:** the minimum of the component confidences, each computed in code from recorded values, with the
   reasons listed.

**Decision.**
- Components (`guardrails/confidence.py`): classification (lowest confidence of any classified document), OCR (lowest
  scanned file), citations (share of non-PASS findings with a verified clause), score (1.0 SCORED, 0.0 UNAVAILABLE),
  memo groundedness.
- `score = min(components)`. `route = LOW_CONFIDENCE` when `score < 0.7` (`config/operations.yaml`).
- The `confidence` node runs after the memo and before the gate. It does not decide anything. The gate still applies
  to every case.
- A LOW_CONFIDENCE case shows its reasons in the underwriter's decision card. Approving it counts as an override and
  needs a written justification (`agents/human.py`), the same rule as any other override.
- The decision is logged (`event=routing`, WARNING when low) and stored in `routing_decision` for the workbench.

**Consequences.**
- Over the 50 supplied applications the threshold routes 0 cases; every routed case in the demo comes from a fault
  (for example the scorecard outage on LN-2026-0030). This is a sign that the threshold is loose for clean data and
  strict for failures. It is a result to report, not a tuning target.
- Any single component below 0.7 routes the case. A document classified at 0.65 therefore goes to a person.
- The score is a rule-based minimum, not a probability. Do not present it as a calibrated confidence.

**Trade-off.** More cases reach a person, which costs underwriter time. The alternative, sending all cases through
without a flag, hides failures. The threshold is configuration: change `config/operations.yaml` and record the reason.
