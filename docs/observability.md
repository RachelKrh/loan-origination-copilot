# Observability: where to look

All three tools start with the app (`docker compose up --build -d`).

| What you want | Where | Notes |
|---|---|---|
| Dashboards | http://localhost:3000 → Dashboards → **Copilot** | Opens without a login (viewing). Editing needs `admin` / `demo123` |
| One application, end to end | Grafana → **Application investigation** → pick the application | Its full log, failed bank calls, cost, groundedness, citations, routing, and a link to its trace |
| Alerts | Grafana → Alerting → Alert rules (folder **Copilot**) | Six rules; each fires into the workbench (see below) |
| Runs, failures, step timings, cost, groundedness | Grafana → **Copilot operations** | Runs, runs needing a person, failed bank calls, p95 time per step, model cost (INR), memo groundedness, citations verified, routing to a person, firing alerts |
| Raw log lines | Grafana → Explore → Loki, e.g. `{job="copilot"} \| json \| level="ERROR"` | Each line has `trace_id`; the **Trace** link opens it in Jaeger |
| Trace waterfall | http://localhost:16686 → service `g1-loan-copilot` | Search by tag `application_ref=LN-2026-0018` |
| Trace in the terminal | `docker compose exec copilot loan traces LN-2026-0018` | Same steps as a tree with timings |
| Audit trail (decisions and steps) | `docker compose exec copilot loan audit-log LN-2026-0018`, or the Audit trail tab | Actor, model, prompt version, rules version |

## What is logged

Every line is JSON, with `ts`, `level`, `msg` and `trace_id`. Fields depend on the event:

- `node`: a workflow step finished (`node`, `step`, `round`, `latency_ms`, `status`)
- `tool_call`: a bank system was called (`tool`, `target`, `ok`, `http_status`, `attempts`, `error_type`, `latency_ms`). A failed call is `WARNING`.
- `llm_fallback`: the language model was unavailable and the offline writer was used
- `decision` and `decision_blocked`: an underwriter decision was submitted, or the gate refused it
- `run_start` and `run_end`: one copilot run, with the status it stopped at

Every line written during a run also carries `application_ref`. Personal data is masked before a line is written.

## Where the data is kept

- The app writes `/app/var/app.log` (JSON lines) and `/app/var/traces.jsonl` in the `copilot-var` volume.
- Promtail reads the log file and sends it to Loki. Loki keeps its data in the `loki-data` volume.
- Jaeger keeps traces in memory, so they are lost when the Jaeger container restarts. The trace file in the app's volume is kept.

## Troubleshooting

- **A dashboard shows "No data"** right after startup: wait about 30 seconds for Promtail to catch up, then refresh.
- **No logs in Loki:** `docker compose logs promtail` shows whether the log file was found.
- **No traces in Jaeger:** check that the copilot container has `OTEL_EXPORTER_OTLP_ENDPOINT` set, and that `docker compose ps` shows `jaeger` running.

## Privacy

Everything runs on the local machine: no log or trace data leaves it. Before anything goes to a shared Loki or Jaeger, the bank's approval is needed (CLAUDE.md rule 4).

## Cost and groundedness

These numbers come from log events, so Grafana reads them the same way as everything else:

| Event | Written when | Fields |
|---|---|---|
| `llm_call` | every model call (offline calls are counted at zero cost) | `model`, `prompt_version`, `tokens`, `cost_inr`, `latency_ms` |
| `memo_grounding` | after each memo is checked | `groundedness_pct`, `items_total`, `items_ungrounded`, `attempts`, `memo_status` |
| `policy_check` | after each policy run | `citations_total`, `citations_unverified`, `citation_pct`, `recommendation` |
| `routing` | after the confidence check (WARNING when routed to a person) | `route`, `score`, `reasons` |

- **Cost** is `tokens / 1000 x cost_per_1k_tokens_inr` (`config/operations.yaml`, currently INR 0.06, an assumption to confirm
  with the Azure contract). Offline runs show INR 0: the demo has no model cost, so the cost panels read 0 until keys are set.
- **Groundedness** is the share of memo items (summary, strengths, risks, reasons, deviations) with no grounding issue left
  on the final memo. Memo-level notes, such as a score that is unavailable, are not counted against an item.
- **Citations verified** is the share of non-PASS policy findings whose quoted clause was found in the index.

## Confidence routing

A case with a component below the threshold (0.7, `config/operations.yaml`) is routed to the underwriter with its reasons.
The Case screen shows a warning banner in the decision card; approving the case needs a written justification. See
[ADR-0009](adr/0009-confidence-routing.md). Routed cases appear as `event=routing` lines with `route="LOW_CONFIDENCE"`.

## Alerts

Rules live in `docker/observability/grafana/provisioning/alerting/rules.yaml`. Names match `docs/runbook.md`.

| Alert | Fires when (last window) | Runbook |
|---|---|---|
| `risk_scorecard` | any scorecard call failed in 5 minutes | 1 |
| `policy_rag` | any policy finding with an unverified citation in 5 minutes | 3 |
| `runs_need_person` | more than 2 runs ended needing a person in 15 minutes (the error-rate alert) | Copilot operations dashboard |
| `step_latency_p95` | slowest step's p95 above 10 s for 2 minutes | trace (`loan traces`) |
| `llm_cost_ceiling` | model cost above INR 100 in the last hour (assumed ceiling) | Copilot operations dashboard |
| `memo_grounding` | a memo item failed the grounding check in 15 minutes | application's Trace and audit trail |

**Delivery.** Grafana posts each change to the copilot's webhook, `POST /api/alerts/webhook` (`services/workbench/backend/app/routers/alerts.py`).
The receiver checks the bearer token (`ALERTS_WEBHOOK_TOKEN`), writes an `event=alert` log line (searchable in Loki) and lists the
alert on the **Quality & trust** screen until it resolves. Production paging (Teams, email, on-call) is a bank choice; change the contact point.

**Not done.** A stale-data alert: the mock bank systems do not publish a data timestamp, so there is no freshness to measure.

**Test it.** `docker compose exec copilot loan fault scorecard 503`, run an application, wait about 90 seconds, then
`docker compose exec copilot loan fault scorecard clear`. The alert fires, the webhook logs it, and the Quality screen lists it.
