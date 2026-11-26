# Workbench API contract (backend `services/workbench/backend` <-> React `services/workbench/frontend`)

All paths are under `/api`. JSON unless stated. Errors: HTTP status with `{"detail": "<human-readable string>"}`.

## Authentication (new)
- `POST /api/login` body `{"user_id": "uw-01", "password": "demo123"}` -> `200 {"token": "<opaque>", "user": Me}`; `401` on bad credentials.
- Every other endpoint except `GET /api/health` needs `Authorization: Bearer <token>`. Missing/expired token -> `401`. The frontend keeps the token in `sessionStorage` (`token`) and shows the login screen on any 401.
- `POST /api/logout` -> `{"status": "ok"}` (frontend also drops the token).
- `GET /api/me` -> `Me`:
  ```json
  {"user_id": "uw-01", "name": "Underwriter One", "role": "underwriter", "can_decide": true, "can_view_originals": true}
  ```
  Roles: `underwriter` (decides), `analyst` (read, views originals, runs the copilot, uploads), `compliance` (read-only, masked text only).
  Demo logins (password `demo123`): `uw-01`, `analyst-01`, `compliance-01`.

## Queue (extended)
`GET /api/queue` -> `{"open": QueueRow[], "decided": DecidedRow[], "running": number, "not_started": number}`
QueueRow keeps every existing field and adds:
- `copilot_status`: `"not_started" | "running" | "awaiting_applicant" | "awaiting_underwriter" | "awaiting_ops" | "done" | "needs_human"`
- `copilot_note`: short text (e.g. `"Not yet processed"`, `"Running: Policy agent"`, `"Blocked: ..."`)

## Running the copilot (new)
- `POST /api/applications/{id}/run` -> `202 {"status": "started"}`; `409` if it has already run (use the case page actions instead). Roles: underwriter, analyst.
- `POST /api/run-all` -> `202 {"started": <n>}` runs every not-started application, one after another, in the background.
- While `copilot.status == "running"` the frontend polls `GET /api/applications/{id}` (case) or `GET /api/queue` every 1.5 s.

## Case bundle (extended)
`GET /api/applications/{id}` -> everything it returned before, plus:
```json
"copilot": {
  "status": "not_started|running|awaiting_applicant|awaiting_underwriter|awaiting_ops|done|needs_human",
  "note": "text for a banner/status line",
  "round": 1,
  "current_node": "policy",            // while running, else null
  "can_upload": true,                    // waiting for applicant documents
  "demo_upload_available": true,         // data/demo_uploads/<id>/ has files for the next round
  "can_retry_score": false,              // score unavailable and waiting for the underwriter
  "blocked_reason": null                 // last gate block reason, e.g. "a rejection must cite ..."
},
"files": [
  {"doc_id": "a1b2c3d4e5f6", "filename": "Kavery_BankStatement_NorthstarBank_2026-01.pdf", "round": 1,
   "doc_type": "bank_statement", "method": "rules", "confidence": 1.0, "pages": 1,
   "pii_masked": {"ACCOUNT": 1, "PERSON": 2}, "injection": false, "needs_review": false}
],
"reason_codes": [ {"code": "R-AMT-01", "label": "...", "clause_no": "14.1", "policy_version": "CPM-2026", "applies": true} ]
```
`reason_codes[].applies` is true when that rule FAILED or was REFERRED for this case with a verified citation. Non-applicable reasons stay selectable (the gate blocks them; that is a demo of rule 3), but the UI lists applicable ones first.
`findings[]` and `chunks[]` keep their shapes. For highlighting: `finding.policy_text` is the exact sentence quoted from the clause, and `chunk.chunk_text` is the full clause/section text; the UI highlights `policy_text` inside `chunk_text` (case-insensitive, whitespace-normalised).

## Documents (new)
- `POST /api/applications/{id}/documents` multipart form, field `files` (one or more). Only when `copilot.can_upload`. -> `202 {"status": "started", "accepted": [names], "rejected": [reasons]}`. The copilot resumes with the next round in the background.
- `POST /api/applications/{id}/documents/demo` -> same as above using the prepared demo re-upload.
- `GET /api/applications/{id}/files/{doc_id}/original` -> the original file bytes (`Content-Type` of the file, `inline`). Roles underwriter/analyst only (403 otherwise). Each first view is audited. The frontend opens it with `fetch` (Authorization header) and shows it via an object URL in a new tab or an `<iframe>` modal.
- `GET /api/applications/{id}/files/{doc_id}/masked` -> `{"filename": "...", "text": "<masked text>", "tables": [[["cell"]]], "injection_matches": ["..."]}` (all roles).

## Underwriter actions
- `POST /api/applications/{id}/decision` body as before `{"outcome": "approved|rejected|sent_back", "rationale": "...", "conditions"?: "...", "approved_amount"?: int, "reason_codes"?: ["R-AMT-01"]}` -> `DecisionRecord` (as before). Role underwriter only (403). If the human gate (code) blocks the decision -> `422 {"detail": "Decision blocked by the human gate: <reason>"}`.
- `POST /api/applications/{id}/decision/retry-los` -> `DecisionRecord` (as before).
- `POST /api/applications/{id}/retry-score` -> `202 {"status": "started"}` (underwriter; only when `copilot.can_retry_score`).

## Agent trace (new)
`GET /api/applications/{id}/trace` -> `TraceStage[]`:
```json
{
  "index": 2, "node": "intake", "label": "1 · Intake agent", "round": 1, "latency_ms": 12, "pending": false,
  "status": "ok|blocked|degraded|error|waiting",
  "summary": [{"label": "Checklist", "value": "5 of 6 present"}],
  "tables": [{"title": "How each document was classified", "columns": ["file", "classified as", "method", "confidence", "evidence"], "rows": [["a.pdf", "bank_statement", "rules", "1.0", "statement, ..."]]}],
  "text": [{"title": "Drafted applicant request", "body": "Dear Applicant, ..."}],
  "guardrails": [{"name": "pii", "passed": true, "action": "masked", "detail": "..."}],
  "tools": [{"step": "classify_llm", "model": "offline-template", "prompt": "intake_classify@v1", "tool": null, "tokens": 0, "status": "ok"}],
  "raw": { }
}
```
A stage with `pending: true` is waiting for a person (underwriter decision, applicant documents, ops retry).

## Unchanged
`GET /api/health`, `GET /api/reason-codes`, `GET /api/applications/{id}/audit`, `GET /api/quality`, memo edit, request edit and hand-off keep their shapes (they now need the token).
