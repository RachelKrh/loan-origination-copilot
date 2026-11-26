# ADR 0005: The human approval gate is a LangGraph interrupt backed by a SQLite checkpointer

**Status:** accepted · **Date:** 2026-11-22

**Decision.** `human_gate` calls `interrupt()`. The run is checkpointed (`var/checkpoints.sqlite`, one thread per application) and resumes only through `service.decide()`, which authenticates the user and requires the underwriter role. The gate then validates the decision again in code: a rejection needs verified clause IDs, an override needs a justification, and amounts are capped. The Action agent refuses to run without a valid underwriter decision. The LOS payload type rejects any other role, and so does the mock LOS.

**Consequences.** Four independent layers stop a bypass. Pausing for days costs nothing, and resuming survives a process restart. Applicant document requests use the same mechanism (`await_applicant`), so a person always reviews and sends them.
