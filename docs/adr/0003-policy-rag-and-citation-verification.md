# ADR 0003: Use R3's policy RAG service over the full manual; verify every citation in code

**Status:** accepted (revised 2026-11-25 for the combined build) · **Date:** 2026-11-22

**Context.** The 412-page manual (`data/policy/`) is indexed by R3 (`services/policy_rag`). R3 split it into 144 numbered sections and 3 annexures, and embedded them with `text-embedding-3-small` in Chroma. The underwriter needs a source, a section and a page for every finding.

**Decision.**
- `services/policy_rag/policy_rag/api.py` serves `POST /search` and `GET /clauses/{id}`. Clause IDs are the manual's section numbers (`6.1`, `15.3`, `AnnexC`).
- **Ranking:**
  - If a Chroma index and an embedding key exist (Azure deployment or OpenAI), the service uses R3's embedding retrieval.
  - Otherwise, or on any error, it uses BM25 over the same chunks. The backend name is returned and shown in the Policy agent's output.
- **Citation check:** `loan_agents.rag.retrieve` calls the service. A citation is *verified* only if the service returns that section **and** the quoted sentence is a substring of the section text.
- **What an unverified citation can't do:**
  - be a rejection reason (`rules.recommend` downgrades it to REFER, and the gate refuses it)
  - stay in the memo (the memo guard removes it)

**Consequences.**
- If the RAG service is down, the system fails safe: REFER, flagged, with an alert on the Quality page.
- The lexical backend needs no key, so the panel demo runs offline. Retrieval quality is measured by `eval/policy_retrieval_20.yaml`: 95% top-3 and 90% top-1 with the lexical backend.
