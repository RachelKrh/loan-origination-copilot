# ADR 0001: The orchestrator is LangGraph code; the "Decision agent" is folded into tools

**Status:** accepted · **Date:** 2026-11-22

**Context.** The reference pattern has an LLM supervisor and a Decision agent. Our rules forbid the LLM from deciding eligibility, scores or amounts (CLAUDE.md rule 1), and we're told not to add agents that don't earn their place (rule 9).

**Decision.** Routing is a deterministic LangGraph `StateGraph` (`src/loan_agents/graph.py`). Eligibility comes from `tools/rules.py` (each rule has a clause ID). The score comes only from the scorecard API. The recommendation is computed by `rules.recommend()` and copied into the memo by code. There are 5 LLM-assisted agents (Intake, Document Intelligence, Policy, Memo, Action, where Action uses no LLM), plus the scorecard tool node.

**Consequences.** Every route is reproducible and testable. The LLM can't skip the human gate. Adding a rule is a YAML change, not a prompt change.
