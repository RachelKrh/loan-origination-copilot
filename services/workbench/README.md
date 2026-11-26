# Underwriter workbench (UI app)

React screens and a FastAPI backend over `copilot.db` (SQLite). The underwriter sees the work queue, the prepared case (memo, documents, policy findings, risk score), the audit trail and the quality dashboard, and makes the decision.

## What it depends on

```
agent workflow ──writes──►  copilot.db  ◄──reads / writes──  UI backend  ◄── React UI
(your teammates)                                                  │
                                                                  └─ decision push ─► LOS mock (/los/.../decision)
```

- **Two dependencies only:** `copilot.db` and the LOS mock service. The backend never reads Chroma, the bureau, core banking or the scorecard.
- **The workflow fills the database.** Everything the screens show is written by the workflow: documents, findings, risk result, memo, audit events.
- **Policy clauses are saved copies.** The policy agent saves each retrieved clause (id, clause number, version, page, score, wording, whether it was cited) in `retrieved_chunk`, so the Policy tab never queries Chroma.
- **The human gate is the underwriter's click.** The backend saves the decision, issues an approval token (`APR-...`), then `los_adapter.push_decision()` sends it to the LOS with an idempotency key. The adapter is plain code with one allowed call and no model involved. If the LOS is down the decision stays saved, the screen shows "Not yet recorded", and Retry resends it with the same key. When the real workflow resumes after the gate, it can call the same adapter.
- **Fixed demo user:** `UW-101`, Senior underwriter. Role-based access can replace this later.

## Run it (Command Prompt)

Start the mock services first (from `mock_services`), on port 8000:

```bash
uvicorn app.main:app --port 8000
```

Then, in a second window, the backend:

```bash
cd ui_app\backend
```

```bash
python -m venv .venv
```

```bash
.venv\Scripts\activate.bat
```

```bash
pip install -r requirements.txt
```

```bash
copy .env.example .env
```

```bash
python -m app.seed
```

```bash
uvicorn app.main:app --port 8100
```

Build the screens once (third window):

```bash
cd ui_app\frontend
```

```bash
npm install
```

```bash
npm run build
```

Open http://localhost:8100. The backend serves the built screens.

For screen development use `npm run dev` instead and open http://localhost:5173. It forwards `/api` calls to port 8100.

### Settings (`backend\.env`)

| Setting | Default | Meaning |
|---|---|---|
| `COPILOT_DB_PATH` | `../data/copilot.db` | Where the database file lives. Keep it on a local disk, not OneDrive or a network folder. |
| `LOS_BASE_URL` | `http://localhost:8000` | The mock LOS. |
| `LOS_API_KEY` | `dev-key` | Same key as the mock services. |
| `LOS_TIMEOUT_SECONDS` | `5` | Per attempt. The adapter makes up to 3 attempts on timeouts, connection errors and 5xx. |

### Start again from clean data

Stop the backend, then:

```bash
python -m app.seed --reset
```

The mock LOS remembers decisions until it restarts (or `POST /admin/reset`), so restart it too. A second decision on the same application would return a conflict, and the screen would say so.

### Tests

```bash
python -m pytest -q
```

## Demo cases

| Application | What it shows |
|---|---|
| LN-2026-0412 Kaveri Packaging | Decision ready. Two deviations, medium risk (648), full memo with citations. Approve, send back or reject. |
| LN-2026-0418 Mehta Agro | Documents missing. Draft request to the applicant that you can edit and hand to the relationship manager. Decision locked. |
| LN-2026-0409 Lakshmi Auto | Clean file, low risk (806). Quick approval. |
| LN-2026-0415, 0420 | Mid-pipeline. Documents and steps only. |

To show a failure being handled, make the LOS fail and decide:

```bash
curl -X PUT -H "X-API-Key: dev-key" -H "Content-Type: application/json" -d "{\"mode\":\"error\",\"status_code\":503,\"remaining\":3}" http://localhost:8000/admin/faults/los
```

The decision saves, the LOS update fails after three attempts, and Retry works once the fault is cleared (`DELETE /admin/faults`).

## API (all under `/api`)

| Call | Purpose |
|---|---|
| `GET /queue` | Open applications (by SLA) and decided ones |
| `GET /applications/{id}` | Everything for one case: steps, banner, documents, findings, retrieved clauses, risk, memo, fairness check, draft request, decision |
| `GET /applications/{id}/audit` | Audit trail |
| `GET /quality` | Dashboard figures |
| `POST /applications/{id}/decision` | Approve, reject (reasons from the approved list) or send back. Needs a rationale |
| `POST /applications/{id}/decision/retry-los` | Resend a saved decision the LOS did not accept |
| `POST /applications/{id}/memo/edit` | Save the underwriter's edited memo (the AI draft is kept) |
| `PATCH /applications/{id}/request`, `POST .../request/hand-off` | Edit the draft request, hand it to the relationship manager |
| `GET /me`, `GET /reason-codes`, `GET /health` | Demo user, approved rejection reasons, status |

## For the teammates writing to `copilot.db`

- The schema is `backend/app/schema.sql`. It is a copy of `R2_Deliverables/ux/schema_ux_sqlite.sql`. Change both together.
- One writer at a time. Use `app.db.write()` (process-wide lock, `BEGIN IMMEDIATE`) and `app.db.connect()` (foreign keys on, WAL, 10 s busy timeout). Keep write transactions short and never hold one open during a model or OCR call.
- Write the policy clause wording you retrieved into `retrieved_chunk`, and the same clause number and version text into `finding` and `memo_claim`, so citations match.
- Every step should add an `audit_event`. The table is append-only.
- Tables and who writes them: see `DATA_DICTIONARY.md`.

AI coding assistant used to scaffold this app: Claude Code.
