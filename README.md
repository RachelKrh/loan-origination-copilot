# G1 Banking: SME Loan Origination Copilot (Northbridge Bank)

An underwriter's copilot for working-capital loans up to INR 50 lakh. Five agents prepare each application file: intake, document intelligence, policy (rules + RAG), credit memo and action. A senior underwriter makes every decision in the workbench. Scores come only from the bank's scorecard API, eligibility from rules code, figures from extraction code, and every policy finding cites a section of the 412-page credit policy manual. All data is synthetic.

This repository combines the team's four parts into one system and one Docker image:

| Part | Folder | Origin |
|---|---|---|
| Agent workflow (LangGraph), guardrails, rules, projector | `src/loan_agents`, `config`, `prompts` | R4 / R5 (capstone engine) |
| Policy RAG over the manual + deterministic document extraction | `services/policy_rag` | R3 (`loan-origination-copilot-rag`) |
| Mock bank systems: LOS, credit bureau, core banking, risk scorecard | `services/mock_services` | `mock_services` |
| Underwriter workbench: React screens + FastAPI backend | `services/workbench` | `ui_app` (UX from R2) |
| 50 sample dossiers (842 PDFs), answer key, policy manual | `data/` | supplied |

## Run the demo

First time on a new machine? Follow [SETUP.md](SETUP.md).


```bash
docker compose up --build -d        # or: make up
open http://localhost:8100          # workbench
```
Sign in as `uw-01` (underwriter), `analyst-01` (analyst: runs the copilot, can't decide) or `compliance-01` (read-only, masked text only). The password for all three is `demo123`.

Other ports: `:8000/docs` for the mock bank APIs and fault injection, `:8200/docs` for the policy RAG.
- Fresh start: `make demo-reset`.
- Panel walkthrough: [docs/demo.md](docs/demo.md).
- No Docker: `make install && make dev` runs the same three services locally.

Keys are optional. Without `.env` the copilot runs in a clearly labelled offline mode (`offline-template` writer, lexical retrieval), and the workflow, rules, scorecard and LOS calls are all real. Add the LLM and embedding keys in `.env` (see the setup checklist below).

Building behind a TLS-inspecting corporate proxy: put the root CA (`*.crt`) in `docker/certs/`.

## Setup checklist (first time)

1. **Install Docker Desktop** and start it. Give it at least 4 GB of memory and 10 GB of disk. Ports 8100, 8000 and 8200 must be free.
2. **Clone the repository** and open a terminal in its folder.
3. **Start the stack:** `docker compose up --build -d`. The first build takes 5 to 15 minutes.
4. **Check health:** `curl http://localhost:8100/api/health` should return `"status":"ok"`.
5. **Optional, real LLM:** copy `.env.example` to `.env`, then fill in one of:
   - `OPENAI_API_KEY` (with `OPENAI_MODEL`, default `gpt-5-mini`), or
   - the Azure OpenAI values (endpoint, key, chat deployment).
   Then run `docker compose up -d --force-recreate`. The app picks Azure when it's fully configured, otherwise OpenAI. Never commit `.env`.
6. **Optional, embedding retrieval:** set `OPENAI_API_KEY` (or the Azure `text-embedding-3-small` deployment) and run `make index` to build the policy index.
7. **Optional, LangSmith tracing:** set `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY` and `LANGSMITH_PROJECT` in `.env`. LangChain's model calls are then traced to LangSmith. Document text can reach LangSmith, so only enable it where that's approved. Jaeger traces stay on the local stack.
8. **Optional, scorecard failure drills:** the bank mock's fault switch is at `:8000/admin/faults`. Use `PUT /admin/faults/scorecard` with `{"mode":"error","status_code":503}` to turn it on, and `DELETE /admin/faults` to turn it off. The switch affects every application that runs while it's on.

## External services and links

| Service | Used for | Where it's configured | Needed? |
|---|---|---|---|
| [OpenAI API](https://platform.openai.com) | chat model (`gpt-5-mini`) and embeddings for the policy index | `OPENAI_API_KEY`, `OPENAI_MODEL` in `.env` | optional (offline mode without it) |
| Azure OpenAI (your tenant) | chat and embeddings, if the bank uses Azure | `AZURE_OPENAI_*` in `.env` | optional |
| [LangSmith](https://smith.langchain.com) | LangChain model-call tracing | `LANGSMITH_*` in `.env` | optional |
| [Docker Desktop](https://www.docker.com/products/docker-desktop/) | runs the stack | host install | yes |
| [uv](https://docs.astral.sh/uv/) | Python dependencies for local (non-Docker) runs | host install | only for `make dev` |
| Node 22 and npm | builds the workbench frontend | container build (or host for `make dev`) | yes |
| Docker Hub: `python:3.12.8-slim`, `node:22.21.1-alpine` | base images for the build | `Dockerfile` | yes (first build) |
| Docker Hub: `jaegertracing/all-in-one:1.62.0` | trace viewer at `http://localhost:16686` | `docker-compose.yml` | yes (for the demo) |
| Docker Hub: `grafana/loki:3.3.2`, `grafana/promtail:3.3.2` | log store and shipper | `docker-compose.yml` | yes (for the demo) |
| Docker Hub: `grafana/grafana:11.4.0` | dashboards at `http://localhost:3000` | `docker-compose.yml` | yes (for the demo) |
| GitHub: [loan-origination-copilot](https://github.com/RachelKrh/loan-origination-copilot) | source repository (branch `g1-combined-demo`) | git remote | for pushing |

Local URLs inside the stack (not external): workbench `http://localhost:8100`, bank mocks and fault controls `http://localhost:8000/docs`, policy RAG `http://localhost:8200/docs`, Jaeger `http://localhost:16686`, Grafana `http://localhost:3000`.

The mock services make no external calls. Everything the app calls on the internet is in the table above, and only when its key is set.

## How one application flows

```
LOS (mock) ──► Load + Document Store ──► 1 Intake ──(gaps)──► applicant request ─► staff upload ─► Intake (round 2)
 (masking, injection scan, R3 field extraction)   │
                                                  └─► 2 Document Intelligence ─► 3 Policy (rules + RAG) ─► 4 Scorecard API
                                                        (metrics in code, R3      (17 rules, each cites a     (8 numbers, no
                                                         cross-document checks)    verified manual section)    location/protected)
     ─► 5 Credit memo (facts only; fairness + grounding guard) ─► 6 Underwriter gate (LangGraph interrupt, role + clause checks,
        issues the APR- approval token) ─► 7 Action agent (typed LOS write, idempotency key, read-back) ─► LOS
```
- **Workbench:** the backend hosts the LangGraph engine. After every node, `loan_agents/workbench_sync.py` writes the state into `copilot.db`. The screens read only that database, so the stepper moves live and earlier rounds stay visible in the Agent trace.
- **Decisions:** the decision button resumes the interrupt. The gate's code decides whether the decision is allowed, and only the Action agent writes to the LOS.

## Results (offline evaluation, `make eval` → [eval/results/report.md](eval/results/report.md))

| Metric | Result | Target |
|---|---|---|
| Document-completeness accuracy (50 applications + 3 re-uploads) | 100% | ≥ 90% |
| Answer-key flaws caught | 10 of 10 | report |
| Policy findings with a verified clause citation | 100% (782) | ≥ 85% |
| Retrieval: expected section in the top 3 (20 questions) | 95% (top 1: 90%) | ≥ 85% |
| Guardrail test cases | 27 of 27 | report |
| Raw PII in audit logs / prompts | 0 / 0 | zero |
| Compliance curveball | 4 of 4 | all |
| Time to memo (offline, per application) | < 1 s | < 5 min |

Tests: `make test` runs 142 tests, all against the real mock APIs and the real policy RAG (in-process):
- 78 agents and workbench (including the concurrency tests)
- 39 mock services
- 25 policy RAG

Tests never call a live model: `tests/conftest.py` sets `LLM_OFFLINE=true`.

## Where the rules of CLAUDE.md §2 are enforced

| Rule | Code |
|---|---|
| LLM never computes scores or figures | `extraction/dossier.py`, `tools/rules.py`, `scorecard/`; `guardrails/grounding.py` rejects numbers not in the facts |
| Only an authenticated underwriter decides | `agents/human.py` (interrupt + validation), `service.decide_as`, workbench `auth.py`, `LosDecisionPayload` (approval token) |
| Every finding/rejection cites a clause | `agents/policy.py` + `rag/retrieve.verify_citation`; gate rejects reasons without a verified failing finding |
| Zero PII in logs / external prompts | `guardrails/pii.py` (mask before store), `llm.py` (`assert_clean`), `audit/logger.py` |
| No gender/religion/location proxies in reasons | `guardrails/fairness.py` (inputs stripped, output filter), scorecard schema `extra="forbid"` |
| Tool allow-list, typed inputs, loop limits | `tools/registry.py`, `guardrails/limits.py` |
| Real mock APIs; handled failures | `tools/enterprise.py`; fault drills via `:8000/admin/faults` (scorecard timeout, LOS outage, RAG down) |

## Repository layout
```
src/loan_agents/   agents/ guardrails/ extraction/dossier.py rag/ scorecard/ tools/ graph.py service.py workbench_sync.py cli.py
services/policy_rag/       R3's package (ingestion, rag) + api.py, sections.py
services/mock_services/    app/ (los, bureau, core_banking, scorecard, admin), seed.json built from the 50 dossiers
services/workbench/        backend/app (FastAPI, auth, engine bridge, trace) + frontend/ (React + Vite)
config/            policy_rules.yaml (17 rules -> manual sections), doc_types.yaml (checklist), users.yaml
data/              applications/ (50 dossiers + index.json + answer key), demo_uploads/, policy/ (manual PDF)
eval/              run_eval.py, policy_retrieval_20.yaml, guardrail_cases.yaml, results/
docs/              demo.md, adr/, data_inventory.md, api_notes.md, runbook.md, screenshots/, background/
scripts/           build_demo_data.py (seed + re-uploads), screenshots.py, make_arch_pdf.py
Dockerfile  docker/start.sh  docker-compose.yml  Makefile  .env.example  .github/workflows/ci.yml
```

## Open questions (for the mentors)
- **Thresholds:** the manual states no numbers ("the illustrative ceiling"). The limits in `config/policy_rules.yaml` are bank-configured values ([ADR 0007](docs/adr/0007-checklist-and-thresholds.md)).
- **Audited financials:** Annexure C lists them as mandatory, but none of the 50 sample packs have them. The checklist follows the packs.
- **Score outage:** continue with "score unavailable" or block the memo (CRO, [ADR 0002](docs/adr/0002-scorecard-unavailable-continues.md))?
- **Cloud:** the target platform is TBD with R2 ([ADR 0006](docs/adr/0006-single-image-deployment.md)).

## AI assistant declaration
This repository was developed with the help of **Claude Code (Anthropic)**, as the capstone rules require. The `mock_services` and `ui_app` components declare the same in their own READMEs.
