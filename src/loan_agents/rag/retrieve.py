"""Policy retrieval over the 412-page credit policy manual, served by R3's RAG service (services/policy_rag).

Contract (services/policy_rag/policy_rag/api.py):
    POST /search        {"query": str, "top_k": int, "filters": {"clause_id"?: str}} -> {"backend", "chunks": [PolicyChunk]}
    GET  /clauses/{id}  -> PolicyChunk with the WHOLE section text | 404
The service ranks with OpenAI text-embedding-3-small over R3's Chroma index when a key is configured, and
with BM25 over the same chunks otherwise. Clause IDs are manual section numbers ("6.1", "15.3", "AnnexC").

Citations are verified against the same service: a citation counts only if the service returns that clause
and the quoted sentence is contained in the clause text. If the service is down, every citation is
unverified, so nothing can become a rejection reason (the rules engine turns an unverified hard reject into
REFER) - a handled failure, not a silent one.
"""
from __future__ import annotations

import re
from typing import Protocol

import httpx

from loan_agents.common.models import PolicyChunk
from loan_agents.common.settings import get_settings
from loan_agents.tools.http import CircuitBreaker, RetryPolicy, call


class RetrieverUnavailable(RuntimeError):
    pass


class PolicyRetriever(Protocol):
    name: str

    def search(self, query: str, k: int = 4, clause_id: str | None = None) -> list[PolicyChunk]: ...

    def get_clause(self, clause_id: str) -> PolicyChunk | None: ...


class RemoteRagRetriever:
    _breaker = CircuitBreaker(threshold=5, cooldown_s=30)
    _policy = RetryPolicy(connect_timeout_s=2, read_timeout_s=8, deadline_s=12, max_attempts=2)

    def __init__(self, base_url: str, api_key: str = "") -> None:
        self.base_url = base_url.rstrip("/")
        self.headers = {"x-api-key": api_key} if api_key else {}
        self.backend = "unknown"
        self._clauses: dict[str, PolicyChunk | None] = {}

    @property
    def name(self) -> str:
        return f"policy-rag ({self.backend})"

    def _client(self) -> httpx.Client:
        return httpx.Client(base_url=self.base_url, headers=self.headers)

    def search(self, query, k=4, clause_id=None):
        with self._client() as c:
            out = call(c, "POST", "/search", policy=self._policy, breaker=self._breaker,
                       json={"query": query, "top_k": k, "filters": {"clause_id": clause_id} if clause_id else {}})
        if not out.ok:
            raise RetrieverUnavailable(f"policy RAG search failed: {getattr(out.error_type, 'value', out.error_type)} "
                                       f"{out.message[:120]}")
        self.backend = out.json.get("backend", self.backend)
        return [PolicyChunk.model_validate(c) for c in out.json.get("chunks", [])]

    def get_clause(self, clause_id):
        if clause_id in self._clauses:
            return self._clauses[clause_id]
        with self._client() as c:
            out = call(c, "GET", f"/clauses/{clause_id}", policy=self._policy, breaker=self._breaker)
        if out.ok:
            chunk = PolicyChunk.model_validate(out.json)
        elif out.last_http_status == 404:
            chunk = None
        else:
            raise RetrieverUnavailable(f"policy RAG clause lookup failed: {getattr(out.error_type, 'value', out.error_type)}")
        self._clauses[clause_id] = chunk
        return chunk

    def health(self) -> dict:
        with self._client() as c:
            out = call(c, "GET", "/health", policy=self._policy, breaker=self._breaker)
        if not out.ok:
            raise RetrieverUnavailable(f"policy RAG health failed: {out.error_type}")
        return out.json


_retriever: RemoteRagRetriever | None = None


def get_retriever() -> RemoteRagRetriever:
    global _retriever
    if _retriever is None:
        s = get_settings()
        _retriever = RemoteRagRetriever(s.rag_base_url, s.rag_api_key)
    return _retriever


def reset_retriever() -> None:
    global _retriever
    _retriever = None


def verify_citation(retriever: PolicyRetriever, clause_id: str | None, quoted_text: str | None
                    ) -> tuple[bool, PolicyChunk | None]:
    if not clause_id or not quoted_text:
        return False, None
    chunk = retriever.get_clause(clause_id)
    if chunk is None:
        return False, None
    norm = lambda s: re.sub(r"\s+", " ", s).strip().lower()  # noqa: E731
    return norm(quoted_text) in norm(chunk.text), chunk
