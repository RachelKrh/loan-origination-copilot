# Threat model: SME loan origination copilot

**Scope.** The copilot (LangGraph engine, policy RAG, mock bank APIs, underwriter workbench, Grafana/Loki/Jaeger)
as built in this repository and run by `docker compose up`. The reference list is the OWASP Top 10 for LLM
Applications, 2025 edition (LLM01 to LLM10), plus the agent-specific and platform risks the list does not cover.
Status: **demo-grade**. Each "gap" is either fixed before the bank runs the copilot or accepted with a named owner.

**Assets.** Applicant documents (personal data: PAN, Aadhaar, account numbers, addresses); masked document
store and originals; credit memos and decisions; the audit trail; the policy index; bank system credentials and
the Azure OpenAI key (if configured); workbench sign-in tokens.

**Trust boundaries.**
1. Applicant documents and their text are *untrusted data* (boundary A).
2. The language model is an external service that must receive masked text only (boundary B).
3. Bank systems (LOS, bureau, core banking, scorecard) are trusted only through typed, allow-listed adapters (boundary C).
4. The underwriter is the only actor who can decide; the system never tells the applicant a decision (boundary D).

**Method.** For each OWASP item: how it applies here, the controls in place (with the file that enforces
them), the evidence, and the residual risk. Evidence paths are relative to the repository root.

## OWASP LLM Top 10 (2025)

| ID | Risk | How it applies here | Controls in place | Evidence | Residual risk and gap |
|---|---|---|---|---|---|
| LLM01 | Prompt injection | Uploaded PDFs, DOCX and XLSX can contain instructions aimed at the model. | Instruction-like lines are flagged (`guardrails/injection.py`) and raised as a HIGH cross-check flag. Document text is neutralised before any prompt. Prompts say document content is data. The score, rules and recommendation come from code, so an injected sentence cannot change a decision. The memo is checked by code after it is written. | `tests/test_guardrails.py`; `eval/guardrail_cases.yaml` (27 cases, 100% pass) | Injection can still bias wording in the narrative. The human gate and the code checks limit the impact. |
| LLM02 | Sensitive information disclosure | Documents hold PAN, Aadhaar, account numbers and addresses. | Masking before any prompt (`guardrails/pii.py`, `assert_clean` in `llm.py`). Logs pass through the same masker (`logs.py`). Originals are readable only by roles with `CAN_OPERATE` (`routers/applications.py`). Raw PII count in audit logs and captured prompts is checked on every evaluation run. | `eval/results/report.md`: 0 raw PII in logs or prompts | Originals sit unencrypted in the `copilot-var` volume. Encryption at rest is a gap (see GAP-2). |
| LLM03 | Supply chain | Python and npm dependencies, base images, observability images. | Dependencies pinned with `uv.lock` and `npm ci` (`package-lock.json`); CI installs with `--frozen`. Image base tags are pinned (`node:22.21.1-alpine`, `python:3.12.8-slim`); observability images pinned (`grafana 11.4.0`, `loki 3.3.2`, `jaeger 1.62.0`). Trivy scans the image in CI. | `.github/workflows/ci.yml`; `Dockerfile`; `docker-compose.yml` | Images are pinned by tag, not digest. Trivy runs with `exit-code: "0"`, so it reports but never blocks (GAP-3). No SBOM and no signature. |
| LLM04 | Data and model poisoning | Poisoned uploads, a changed policy manual, or altered prompts could change behaviour. | No model training or fine-tuning. The policy index is rebuilt from one versioned PDF and checked by SHA-256 (`policy_rag/sections.py`, `load_or_build`). Prompts are versioned files in git and their version is written to the audit log (`llm.py`). | `services/policy_rag/policy_rag/sections.py`; `prompts/` | Nothing checks who may change `prompts/` or the policy PDF at run time; the git review is the control. Needs a change-approval step for the bank. |
| LLM05 | Improper output handling | Model text is shown in the workbench and written to the LOS. | The workbench renders text through React, which escapes it; no raw-HTML rendering was found (`grep dangerouslySetInnerHTML` = none). The LOS write uses a typed payload (`LosDecisionPayload`, `tools/registry.py`) and an approval token issued only by the gate. | `services/workbench/frontend/src`; `tools/registry.py` | Model text is not HTML-sanitised on the server, so the rule depends on React escaping. Keep it that way. |
| LLM06 | Excessive agency | The agent could call bank systems or write decisions. | No model has tools. Tools are a fixed list of typed functions (`TOOLS` in `tools/registry.py`), and the adapters call only the configured bank URLs (`tools/enterprise.py`). The Action step runs only after an authenticated underwriter approves (`agents/human.py`). Loop limits: 40 steps, 30 tool calls, 60,000 model tokens, 300 s per request (`common/settings.py`, `guardrails/limits.py`). | `tests/test_workflow.py`; `tests/test_routing.py` | One service identity calls all four bank systems. Per-agent identities are a gap for production (GAP-4). |
| LLM07 | System prompt leakage | Prompts describe the credit rules. | Prompts hold no secrets or credentials. Captured prompts (masked) are kept in `var/prompts/captured.jsonl` for the PII scan. | `llm.py` (`_capture`) | Anyone with volume access can read the captured prompts. Treat `var/` as confidential. |
| LLM08 | Vector and embedding weaknesses | The policy index is the only retrieval source. | Every citation is verified by finding the quoted sentence in the indexed clause (`rag/retrieve.py`, `verify_citation`). Unverified findings cannot be rejection reasons. The index has clause, section, version and page metadata. | `eval/results/report.md` (citation 100%, retrieval top-3 95%) | No role-based filtering on the index (GAP-5). Not needed for one corpus, but the checklist asks for it. Effective dates are not in the index metadata (GAP-6). |
| LLM09 | Misinformation | The memo could state an unsupported fact or figure. | Every memo item must cite fact IDs that exist; every number must appear in a fact; the recommendation must equal the rules output (`guardrails/grounding.py`). Failed items are regenerated, then removed and the memo is marked NEEDS_REVIEW. Groundedness is logged and alerted (`memo_grounding`). Low-confidence cases go to a person (`guardrails/confidence.py`). | `tests/test_guardrails.py`; Grafana rule `memo_grounding` | Wording can still be wrong even when the figures are right. An underwriter reads the memo before deciding. |
| LLM10 | Unbounded consumption | Long runs, retries and token use could exhaust budget or capacity. | Loop limits in code (above). Scorecard retries are bounded (3 attempts, 20 s deadline). The circuit breaker opens after 5 failures. Cost is logged per model call and alerted at INR 100 per hour (Grafana rule `llm_cost_ceiling`). | `guardrails/limits.py`; `tools/http.py`; Grafana rules | No rate limiting on the public HTTP endpoints and no login lockout (GAP-7). |

## Agent and platform risks outside the OWASP list

| Risk | Control in place | Residual risk and gap |
|---|---|---|
| Authentication and sessions | Role-based login (`auth.py`); signed tokens (HMAC over user and expiry); roles `underwriter`, `analyst`, `compliance`. Only an underwriter can decide (`service.py`, `agents/human.py`). | The session secret defaults to `change-me-demo-only` (`common/settings.py`). **Must be set from the secret store before any shared use (GAP-1).** `config/users.yaml` stores SHA-256 hashes of the demo passwords, not the passwords. |
| Unauthorised decisions | The gate validates the approver's identity and role in code, requires a supported clause for a rejection and a written justification for an override or a low-confidence approval, and is an interrupt that the graph cannot pass without a valid decision. | Covered by `tests/test_routing.py` and `tests/test_workflow.py`. |
| Mock bank API access | Every call except `/health` needs `X-API-Key` (`mock_services/app/security.py`). | The default key `dev-key` is in the Dockerfile. Replace it outside the demo. |
| Observability data exposure | Logs and traces are masked before writing. Grafana allows anonymous viewing (for the local demo only). | Anonymous Grafana exposes application references and cost to anyone who can reach port 3000 (GAP-8). Put Grafana behind the bank's identity provider. |
| Alert webhook | The receiver needs a bearer token (`ALERTS_WEBHOOK_TOKEN`) and logs each alert (`routers/alerts.py`). | The token is a demo value in `docker-compose.yml` and in the Grafana contact point. Move it to the secret store (GAP-1). |
| Denial of service on the demo | Single worker; loop limits; timeouts. | No load test has been run (GAP-9). |
| Data retention | Retention per dataset is listed in `docs/data_inventory.md`. | Retention is not yet enforced by code; the volume is kept until `make demo-reset`. |

## Gaps and owners

| ID | Gap | Owner | Needed before |
|---|---|---|---|
| GAP-1 | Secrets (session secret, webhook token, mock key, LLM key) are demo values in code or compose. Move them to the bank's secret store. | R5 | Any shared or production use |
| GAP-2 | Encryption at rest for the `copilot-var` volume (originals, document store, checkpoints). | R5 with R2 | Production |
| GAP-3 | Trivy runs with `exit-code: "0"`. Set it to fail on CRITICAL, and pin base images by digest. | R5 | Production |
| GAP-4 | Per-agent identities and least-privilege access to each bank system. | R2 | Production |
| GAP-5 | Role-based filtering on the policy index. | R3 | Production |
| GAP-6 | Effective date in the index metadata. | R3 | Production |
| GAP-7 | Rate limiting on public endpoints and login lockout after repeated failures. | R5 | Production |
| GAP-8 | Grafana and Jaeger behind the bank's identity provider, not anonymous. | R5 | Any shared use |
| GAP-9 | Load test with a stated result (peak load per hour). | R5 | Go-live |
