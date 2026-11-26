# Runbook: top 5 failures

| # | Symptom | Likely cause | What the system does | Operator action |
|---|---|---|---|---|
| 1 | Risk tab "has not returned a score"; stepper Risk = failed; alert `risk_scorecard` | Scorecard down or slow | 3 attempts within 20 s (5 s read timeout), then UNAVAILABLE; memo NEEDS_REVIEW; breaker opens after 5 failures | Check `curl :8000/health` and the faults (`GET /admin/faults`). When healthy, the underwriter clicks **Retry risk score** |
| 2 | Decision card "Not yet recorded" (LOS) | LOS 5xx or timeout | Decision kept in the workflow (`await_ops`); the write is idempotent | Fix the LOS, then **Retry LOS update** (or `loan retry-write <app>`) |
| 3 | Findings "Citation NOT verified"; alert `policy_rag`; recommendation REFER | RAG service down, or a clause missing from the index | Fails safe: nothing unverified can be a rejection reason | `curl :8200/health`, `loan check-policy`; rebuild the cache (`python -m policy_rag.sections`) or the index (`make index`) |
| 4 | Copilot status "Needs a person: … limit exceeded" or "interrupted by a restart" | Loop or tool budget hit, or the container restarted mid-run | Halts and records a `limits` guardrail event | Read the Agent trace and Audit trail; start the copilot again on the case |
| 5 | Document flagged PROMPT_INJECTION / UNREADABLE_DOCUMENT | Instruction-like text, or a scan with no text layer | Text removed from model input, flagged HIGH; an unreadable document fails its checklist item | Review the document; send back for a clean copy. Tesseract OCR is in the image |

**Degraded modes:** each is labelled in the UI and the audit trail.
- No Azure keys: the offline writer.
- No embedding index: the lexical retriever.
- Bureau or core banking down: score unavailable and REFER.

**Rollback:** CI tags each image with the commit SHA. Redeploy the previous tag; the `/app/var` volume is kept.
**Fresh demo:** `make demo-reset`, which drops the volume. The mock LOS reseeds on start.
