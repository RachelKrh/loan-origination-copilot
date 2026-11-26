# API notes (as used by the copilot)

All three services run in the one container. Swagger UIs are at `:8000/docs`, `:8200/docs` and `:8100/docs`.

## Bank systems: `services/mock_services` (:8000, header `X-API-Key`)

| Call | Used by | Notes |
|---|---|---|
| `GET /los/applications?limit=` | workbench start-up | Registers the 50 applications |
| `GET /los/applications/{app_id}` | Loader | Business name, customer token, requested amount, tenor |
| `PATCH /los/applications/{id}/stage` | (allow-listed status sync) | Can never set `decided` |
| `POST /los/applications/{id}/decision` | Action agent only | Needs `Idempotency-Key` and an `approval_token` starting with `APR-` (gate-issued). A rejection needs `reason_codes`. 409 on a second decision |
| `GET /los/applications/{id}/decision` | Action agent | Read-back verification (outcome, decided_by, token) |
| `GET /bureau/scores/{customer_id}` | Policy agent | Score, delinquencies, worst DPD in 12 months, enquiries |
| `GET /core-banking/customers/{id}/accounts`, `/kyc` | Document Intelligence | Relationship years, 12-month average balance, KYC status |
| `POST /scorecard/score` | Scorecard node | Exactly 8 numbers; protected and proxy fields refused by name; 422 not retried |
| `PUT/DELETE /admin/faults/{service}`, `POST /admin/reset` | demo | `latency`, `error`, `timeout`, sticky or for N requests |

Latency is under 10 ms per call. Faults are injected only on request. Client policy:
- **Reads:** 3 attempts, 20 s deadline.
- **Scorecard:** 3 attempts, 5 s read timeout, 20 s deadline.
- **LOS write:** 3 attempts.

A circuit breaker per service opens after 5 consecutive failures.

## Policy RAG: `services/policy_rag` (:8200)

| Call | Notes |
|---|---|
| `GET /health` | Backend (`lexical`, or `openai-embeddings` when an index and key exist), 147 sections, 1,975 chunks |
| `POST /search` | `{"query", "top_k", "filters": {"clause_id"?}}` → chunks with `clause_id`, `section_title`, `page`, `page_end`, `chunk_id`, `score` |
| `GET /clauses/{id}` | The whole section text (used for citation verification); 404 if unknown |

## Workbench: `services/workbench` (:8100)
See [workbench_api_contract.md](workbench_api_contract.md). All endpoints except login and health need a Bearer session token.
