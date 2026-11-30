# Deployment: steps, strategy and rollback

**Status.** CI builds, tests, evaluates and scans the image (`.github/workflows/ci.yml`). The deploy job is not
written yet: the platform is still open (ADR-0004 and ADR-0006 name Azure Container Registry and Container Apps,
marked TBD). The cloud choice belongs to R2 and needs the team's and the mentors' decision before the deploy job
is written. The steps below are the procedure the deploy job will follow.

## Pipeline (what runs today, in order)

1. **Test job** (`ci.yml`, job `test`): `uv sync --frozen`; frontend `npm ci`, build and lint; `pytest` for the engine
   and workbench (76 tests); mock-service tests (39); policy-RAG tests (25); offline evaluation over the 50
   applications (`eval/run_eval.py`). The evaluation report is uploaded as the `eval-report` artifact.
2. **Image job** (`ci.yml`, job `image`, needs `test`): `docker build` tagged with the commit SHA; start the
   container and wait for `GET /api/health` on port 8100; Trivy scan (currently reports only, GAP-3 in the threat model).

## Steps to deploy (for the deploy job, once the platform is chosen)

1. **Gate.** Deploy only from `main` after the test and image jobs pass. Require one approval from the release
   owner (R4) and one from R5 (security and ops checklist).
2. **Push the image.** Log in to the registry with a short-lived federated identity (no long-lived key in CI). Push
   `g1-banking-copilot:<git-sha>`. Never overwrite a tag.
3. **Configure secrets outside the image.** Set these in the platform's secret store, not in `docker-compose.yml`
   or `.env`: `SESSION_SECRET` (replace `change-me-demo-only`), `ALERTS_WEBHOOK_TOKEN`, `MOCK_API_KEY`, and the Azure
   OpenAI key and endpoint if the model is used. The Grafana contact point must read the same token.
4. **Deploy to staging** with the same image and configuration shape. Run the smoke test:
   - `GET /api/health` on :8100, `GET /health` on :8000 and :8200 (these are the three processes in `docker/start.sh`).
   - Sign in as an underwriter; open LN-2026-0018 (a clean file) and check it reaches the decision step.
   - Check that Grafana lists the six alert rules and the `copilot-ops` contact point.
5. **Promote to production** with a recreate, not a blue-green switch (see strategy below). Keep the previous
   image tag running until the smoke test passes.
6. **Watch for 30 minutes.** Keep the Copilot operations dashboard open. Any alert in the "Firing alerts" panel
   stops the rollout; see the runbook for each alert.

## Strategy

- **Chosen: recreate with a short window, then rollback by tag.** The copilot keeps its state in one volume
  (SQLite checkpoints, `copilot.db`, document store). Two copies cannot write to that volume at once, so a
  blue-green or canary split needs the state moved to a managed database first. That move is an ADR (not written yet).
- **Why it is safe for now:** the schema change in this release (`routing_decision`) is additive. It is created with
  `CREATE TABLE IF NOT EXISTS` on start (`workbench_sync.MIGRATIONS`), and older code ignores the new table.
  A rollback to the previous image therefore needs no data migration.
- **Canary later:** once state is in a managed database, route 10% of new applications to the new revision for one
  working day, compare the groundedness, citation and confidence routing panels with the previous week, then promote.

## Rollback

1. Find the last good tag (the previous SHA deployed to production. The registry must keep every SHA tag: set that in the registry's retention policy).
2. Redeploy that tag with the same secrets. The state volume is kept.
3. Check `GET /api/health`, sign in, and open one application that was decided before the rollback.
4. Record the rollback in the change log with the reason and the alert or incident that caused it.
5. If the problem is in an agent's output rather than in the image, do not roll back: pause new runs by stopping
   the copilot process and tell the underwriters to use the manual process until the fix is released.

## Local equivalent (the demo)

`docker compose up --build -d` builds the same image and starts the same processes, plus Jaeger, Loki, Promtail and
Grafana. `make demo-reset` clears the state volume for a fresh demo; never run it against a shared environment.
