# ADR 0002: When the scorecard fails, continue with "score UNAVAILABLE" (pending CRO confirmation)

**Status:** accepted (provisional) · **Date:** 2026-11-22

**Decision.** On timeout, 5xx, 429 or a malformed response, the client retries (3 attempts, backoff with jitter, a 45 s deadline, a circuit breaker) and then returns `UNAVAILABLE`. No score is ever estimated. The memo is produced, clearly marked NEEDS_REVIEW. An approval without a score counts as an override, so it needs a written justification. The underwriter can choose RETRY_SCORE. Missing or invalid inputs mean the API is not called and the file goes back to the documents step.

**Why.** It keeps turnaround moving while making the gap impossible to miss. If the CRO prefers to block, make the memo node route to `NEEDS_HUMAN` when `scorecard.status != "SCORED"`; that's a one-line change in `graph.after_scorecard`.
