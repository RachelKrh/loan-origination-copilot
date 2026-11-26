#!/bin/sh
# Starts the three services in one container. If any of them exits, the container stops (so the
# orchestrator restarts it). Order: bank mocks and RAG first, then the workbench (it registers the
# LOS applications at start-up and waits up to 60 s for the LOS).
set -e
cd /app
uvicorn app.main:app --app-dir services/mock_services --host 0.0.0.0 --port 8000 --log-level warning &
P1=$!
uvicorn policy_rag.api:app --app-dir services/policy_rag --host 0.0.0.0 --port 8200 --log-level warning &
P2=$!
uvicorn app.main:app --app-dir services/workbench/backend --host 0.0.0.0 --port 8100 &
P3=$!
echo "Workbench: http://localhost:8100   Bank mocks: http://localhost:8000/docs   Policy RAG: http://localhost:8200/docs"
trap 'kill $P1 $P2 $P3 2>/dev/null' INT TERM
while kill -0 $P1 2>/dev/null && kill -0 $P2 2>/dev/null && kill -0 $P3 2>/dev/null; do sleep 2; done
echo "a service stopped; shutting down"; kill $P1 $P2 $P3 2>/dev/null; exit 1
