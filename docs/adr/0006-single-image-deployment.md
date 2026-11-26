# ADR 0006: One repository, one image, three processes

**Status:** accepted · **Date:** 2026-11-25

**Context.** The team built four parts separately: the agent engine, R3's RAG, the mock bank services and the workbench UI. The panel demo has to start reliably on one laptop, and mentors may change inputs live.

**Decision.**
- **One repository:** the engine at the root and the other three under `services/`, sharing one `pyproject.toml` and `uv.lock`.
- **One multi-stage `Dockerfile`:** a Node stage builds the React screens, and a Python stage runs `docker/start.sh`. That script starts:
  - `mock_services` on :8000
  - `policy_rag` on :8200
  - the workbench on :8100, which hosts the LangGraph engine in-process
- **Failure handling:** if any process exits, the container exits, so the orchestrator restarts it.
- **State:** lives in a volume (`/app/var`): checkpoints, `copilot.db`, masked document store, originals, audit JSONL.

**Consequences.**
- `docker compose up` starts the whole demo, and `make dev` runs the same three processes without Docker.
- Services talk over localhost HTTP with the same contracts they would use when split. Production can run them as separate containers (for example Azure Container Apps, TBD with R2) with no code change: only the base URLs change.
- The mock LOS is in memory and reseeds on restart. `make demo-reset` clears the volume as well, so the two stay consistent.
