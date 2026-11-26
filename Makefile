.PHONY: install up down logs dev stop test eval check-policy data index demo-reset ui-build docker-build arch-pdf

PY := PYTHONPATH=src:services/policy_rag uv run --no-dev
DEV_ENV := DATA_DIR=var CHECKPOINT_DB=var/checkpoints.sqlite WORKBENCH_DB=var/copilot.db POLICY_SECTIONS_PATH=var/cache/policy_sections.json

install:        ## Python deps (uv) + frontend deps (npm)
	uv sync --python 3.12
	cd services/workbench/frontend && npm ci

up:             ## the demo: build and start the single container (http://localhost:8100)
	docker compose up --build -d
	@echo "Workbench http://localhost:8100  (uw-01 / analyst-01 / compliance-01, password demo123)"

down:
	docker compose down

logs:
	docker compose logs -f

demo-reset:     ## fresh demo: drop the container's data volume and restart (mocks reseed on start)
	docker compose down -v && docker compose up -d

dev: ui-build   ## the same three services without Docker (Ctrl+C stops all)
	@mkdir -p var/cache
	@trap 'kill 0' INT TERM; \
	$(DEV_ENV) $(PY) uvicorn app.main:app --app-dir services/mock_services --port 8000 --log-level warning & \
	$(DEV_ENV) $(PY) uvicorn policy_rag.api:app --app-dir services/policy_rag --port 8200 --log-level warning & \
	sleep 2; $(DEV_ENV) $(PY) uvicorn app.main:app --app-dir services/workbench/backend --port 8100 & \
	wait

dev-reset:      ## clear local (non-Docker) state; restart `make dev` afterwards
	rm -rf var/
	@echo "var/ cleared; restart 'make dev' (that also reseeds the mock LOS and clears faults)."

ui-build:
	cd services/workbench/frontend && npm run build

test:           ## all suites: agents + workbench (tests/), mock services, policy RAG
	uv run pytest -q
	cd services/mock_services && ../../.venv/bin/python -m pytest -q
	cd services/policy_rag && ../../.venv/bin/python -m pytest -q

eval:           ## offline evaluation over the 50 applications -> eval/results/report.md
	uv run python eval/run_eval.py

check-policy:   ## every rule's clause resolves in the policy index (needs `make dev` or `make up`)
	$(PY) loan check-policy

data:           ## rebuild the mock seed, application index and demo re-uploads from the 50 dossiers
	uv run python scripts/build_demo_data.py

index:          ## build R3's Chroma embedding index (needs OPENAI_API_KEY or the Azure embedding deployment)
	POLICY_ROOT=data/policy CHROMA_PERSIST_DIRECTORY=var/chroma $(PY) python -m policy_rag.rag.index --source policy

docker-build:
	docker build -t g1-banking-copilot .

arch-pdf:
	uv run python scripts/make_arch_pdf.py docs/agent_architecture.pdf
