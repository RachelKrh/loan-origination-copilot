# Data dictionary: copilot.db

SQLite. Timestamps are ISO 8601 UTC text, booleans are 0 or 1, lists are JSON text, money is whole rupees. All data is synthetic. Schema: `backend/app/schema.sql`.

"Writer" is who should put the data in. "Screen" is where the UI shows it.

| Table | What it holds | Writer | Screen |
|---|---|---|---|
| `app_user` | The fixed underwriter and the relationship manager | Seed / admin | Header, decision, audit |
| `application` | One row per loan application: business, amount, tenor, stage, submitted and SLA due times | Workflow (intake), synced from the LOS | Queue, case header |
| `workflow_step` | The six pipeline steps per application, with status and a note | Workflow; the UI marks `decision` done | Stepper |
| `required_document` | The document checklist per product | Seed / config | Documents tab (names) |
| `application_document` | One checklist line per application: status, counts received and required, finding note, `attention` flag | Workflow (rules check) | Documents tab, queue completeness |
| `document_file` | Uploaded files: tokenised storage path, pages, readability, detected type | Extraction pipeline | Not shown directly |
| `extracted_field` | Values read from documents, with page and confidence | Extraction pipeline | Not shown directly |
| `derived_metric` | Numbers calculated in code from extracted fields (turnover, balances, bounces, variances) | Extraction / metrics code | Not shown directly |
| `finding` | Rule and policy results: check, result (pass, deviation, pass with note), computed value, threshold, clause number, version, quoted wording, detail. Missing-document findings use `kind = 'missing_doc'` | Rules engine, policy agent | Policy tab, attention banner, queue flags |
| `retrieved_chunk` | Clauses the policy agent retrieved: rank, score, cited or not, Chroma chunk id, clause, version, section path, page, **saved wording** | Policy agent | Policy tab, clause pop-up |
| `risk_result` | Score, band, scorecard version, reason codes (JSON), status | Workflow (scorecard call) | Risk tab, queue band |
| `memo` | Memo draft: version, status, prompt version, model, seconds taken, AI disclosure | Memo agent; the UI sets status `edited` | Memo tab, dashboard |
| `memo_claim` | One row per memo sentence with its policy citation (`clause_no`, `policy_version`), `evidence_label` text and the finding it rests on | Memo agent | Memo tab (citation chips) |
| `memo_revision` | The underwriter's edited memo text | UI | Memo tab |
| `fairness_check` | Protected attributes in input, proxy fields excluded, reasons mapped, lint result, redrafts | Guardrail layer | Fair-lending panel |
| `reason_code` | The approved rejection reasons, each mapped to a clause | Seed / compliance | Reject list |
| `decision` | The underwriter's decision, rationale, conditions, amount, approval token, idempotency key, and the LOS push result (`los_status`, `los_error`, `los_pushed_at`) | UI backend | Decision card, queue "Decided" |
| `decision_reason` | Rejection reasons chosen for a decision | UI backend | Decision card |
| `applicant_request` | Draft request for missing documents: subject, body, missing items (JSON), status, who it was handed to | Intake agent; the UI edits and hands over | Memo tab when no memo exists |
| `audit_event` | Append-only log of every step: actor, action, version stamps, PII tokens masked, injection scan | Everything | Audit trail |
| `guardrail_event` | Blocks and masking events by kind | Guardrail layer | Dashboard |
| `cost_record` | Cost per step per application (tokens, OCR pages, rupees) | Workflow | Dashboard (cost per application) |
| `dependency_health` | Latest latency and status per external service | Monitoring | Dashboard alerts |
| `eval_run`, `eval_result` | Evaluation runs and per-case results (ground truth in `expected`) | Evaluation scripts | Dashboard accuracy (shows "pending eval" until loaded) |

## Views the UI reads

| View | Purpose |
|---|---|
| `v_work_queue` | Open applications with completeness %, risk band, deviation count (policy findings only) and documents with gaps |
| `v_eval_accuracy` | Latest accuracy per evaluation kind |
| `v_quality_today` | Median and 95th percentile memo time, applications today, requests sent, guardrail blocks, PII in logs, average cost |

## Rules enforced by the database

- Foreign keys (turn on `PRAGMA foreign_keys = ON` for every connection).
- `audit_event` cannot be updated or deleted.
- `decision.rationale` cannot be blank, and `approval_token` is unique.
- Allowed values for stages, statuses, results, outcomes and kinds are checked.
- Lists stored as JSON must be valid JSON.

## Two conventions that matter

- A missing document is a row in `application_document` with status `missing`, not an absent row. The queue's completeness figure depends on this.
- A citation is the same clause number and version text in `retrieved_chunk`, `finding` and `memo_claim`, plus the Chroma chunk id in `retrieved_chunk`. The UI matches clause pop-ups on clause number and version.
