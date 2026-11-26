# ADR 0008: The workbench reads a projection of the workflow state; decisions go through the LangGraph gate

**Status:** accepted · **Date:** 2026-11-25

**Context.**
- The `ui_app` workbench was designed to read `copilot.db` (R2's UX schema) and to push decisions to the LOS itself.
- The engine keeps its state in LangGraph checkpoints, and CLAUDE.md rule 2 requires an authenticated underwriter and a gate that can't be bypassed.

**Decision.**
- **Projection:** after every node, `loan_agents/workbench_sync.py` writes the state into the workbench tables: application, documents, findings, retrieved_chunk, risk_result, memo, memo_claim, fairness_check, decision, audit_event and guardrail_event. The screens never call agents, the bank APIs or Chroma.
- **Engine hosting:** the workbench backend hosts the engine with one background worker, so there is a single writer.
- **Decisions:**
  - The decision endpoint resumes the `human_gate` interrupt; it no longer posts to the LOS.
  - The gate validates the decision and issues the `APR-` approval token. The Action agent writes to the LOS.
  - `ui_app`'s direct LOS adapter is removed.
- **Login:** replaces the fixed demo user. Signed session tokens carry the roles underwriter, analyst and compliance.

**Consequences.**
- One source of truth (the checkpoints) and live progress on screen.
- The Agent trace tab reads the checkpoint history, so earlier rounds stay visible.
- The schema gains a `copilot_run` table and two roles, analyst and compliance.
