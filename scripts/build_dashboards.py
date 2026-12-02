"""Write the two Grafana dashboards in docker/observability/grafana/dashboards/ (run once after editing).

    .venv/bin/python scripts/build_dashboards.py
"""
import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "docker" / "observability" / "grafana" / "dashboards"
LOKI = {"type": "loki", "uid": "loki"}


def stat(id_, title, expr, x, y, w=6, h=4, unit="none", no_value="0", red_at=1):
    return {"id": id_, "type": "stat", "title": title, "datasource": LOKI, "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "fieldConfig": {"defaults": {"unit": unit, "noValue": no_value, "thresholds": {"mode": "absolute", "steps": [
                {"color": "green", "value": None}, {"color": "red", "value": red_at}]}}, "overrides": []},
            "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                        "colorMode": "value", "graphMode": "none", "textMode": "value"},
            "targets": [{"refId": "A", "expr": expr, "queryType": "range", "instant": True}]}


def alertlist(id_, title, x, y, w=24, h=8):
    return {"id": id_, "type": "alertlist", "title": title, "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "options": {"showOptions": "current", "maxItems": 20, "sortOrder": 1, "dashboardAlerts": False,
                        "alertInstanceLabelFilter": "", "stateFilter": {"firing": True, "pending": True,
                        "noData": False, "normal": False, "error": False}}, "targets": []}


def series(id_, title, expr, x, y, legend, unit="short", w=12, h=8):
    return {"id": id_, "type": "timeseries", "title": title, "datasource": LOKI, "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "fieldConfig": {"defaults": {"unit": unit, "custom": {"drawStyle": "bars", "fillOpacity": 60}}, "overrides": []},
            "options": {"legend": {"displayMode": "list", "placement": "bottom"}},
            "targets": [{"refId": "A", "expr": expr, "queryType": "range", "legendFormat": legend}]}


def logs(id_, title, expr, x, y, w=24, h=10):
    return {"id": id_, "type": "logs", "title": title, "datasource": LOKI, "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "options": {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending", "enableLogDetails": True},
            "targets": [{"refId": "A", "expr": expr, "queryType": "range"}]}


def text(id_, title, content, x, y, w=24, h=3):
    return {"id": id_, "type": "text", "title": title, "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "options": {"mode": "markdown", "content": content}}


operations = {
    "uid": "copilot-operations", "title": "Copilot operations", "tags": ["copilot", "operations"],
    "timezone": "browser", "editable": True, "schemaVersion": 39, "refresh": "10s",
    "time": {"from": "now-6h", "to": "now"},
    "description": "Runs, bank-system failures, step latency and warnings, from the app's structured logs.",
    "templating": {"list": []},
    "panels": [
        stat(1, "Runs in the selected range", 'sum(count_over_time({job="copilot", event="run_end"}[$__range]))', 0, 0),
        stat(2, "Runs that need a person", 'sum(count_over_time({job="copilot", event="run_end", level="ERROR"}[$__range]))', 6, 0),
        stat(3, "Failed bank calls", 'sum(count_over_time({job="copilot", event="tool_call", level="WARNING"}[$__range]))', 12, 0),
        stat(4, "Decisions blocked by the gate", 'sum(count_over_time({job="copilot", event="decision_blocked"}[$__range]))', 18, 0),
        series(5, "Failed bank calls by system",
               'sum by (target) (count_over_time({job="copilot", event="tool_call", level="WARNING"} | json [5m]))', 0, 4, "{{target}}"),
        series(6, "Step latency, p95 (ms), by step",
               'quantile_over_time(0.95, {job="copilot", event="node"} | json | unwrap latency_ms [5m]) by (node)', 12, 4,
               "{{node}}", unit="ms"),
        logs(7, "Warnings and errors", '{job="copilot"} | json | level=~"WARNING|ERROR"', 0, 12),
        # ---- cost and groundedness (values are logged per model call and per memo)
        stat(8, "Model cost, INR (selected range)",
             'sum(sum_over_time({job="copilot", event="llm_call"} | json | unwrap cost_inr [$__range]))', 0, 22,
             unit="currencyINR", no_value="0", red_at=100),
        stat(9, "Model calls (selected range)", 'sum(count_over_time({job="copilot", event="llm_call"}[$__range]))', 6, 22),
        stat(10, "Memo groundedness, average",
             'avg(avg_over_time({job="copilot", event="memo_grounding"} | json | unwrap groundedness_pct [$__range]))',
             12, 22, unit="percent", no_value="n/a", red_at=100),
        stat(11, "Policy citations verified, average",
             'avg(avg_over_time({job="copilot", event="policy_check"} | json | unwrap citation_pct [$__range]))',
             18, 22, unit="percent", no_value="n/a", red_at=100),
        series(12, "Model cost per hour (INR)",
               'sum(sum_over_time({job="copilot", event="llm_call"} | json | unwrap cost_inr [1h]))', 0, 26, "INR per hour",
               unit="currencyINR"),
        series(13, "Memo groundedness over time (%)",
               'avg(avg_over_time({job="copilot", event="memo_grounding"} | json | unwrap groundedness_pct [15m]))',
               12, 26, "groundedness %", unit="percent"),
        stat(14, "Cases routed to a person (low confidence)",
             'sum(count_over_time({job="copilot", event="routing"} | json | route="LOW_CONFIDENCE" [$__range]))', 0, 34, w=8),
        stat(15, "Model calls that used the offline writer",
             'sum(count_over_time({job="copilot", event="llm_call"} | json | model="offline-template" [$__range]))', 8, 34, w=8),
        stat(16, "Alerts firing now", 'sum(count_over_time({job="copilot", event="alert", alert_state="firing"}[15m]))', 16, 34, w=8,
             red_at=1),
        alertlist(17, "Firing alerts (Grafana alert rules)", 0, 38),
    ],
}

investigation = {
    "uid": "application-investigation", "title": "Application investigation", "tags": ["copilot", "investigation"],
    "timezone": "browser", "editable": True, "schemaVersion": 39, "refresh": "",
    "time": {"from": "now-24h", "to": "now"},
    "description": "Pick an application: its full log, its failed bank calls and a link to its trace in Jaeger.",
    "templating": {"list": [{
        "name": "application_ref", "label": "Application", "type": "query", "datasource": LOKI,
        "query": {"label": "application_ref", "refId": "LokiVariableQueryEditor-VariableQuery",
                  "stream": '{job="copilot"}', "type": 1},
        "refresh": 2, "current": {}, "includeAll": False, "multi": False}]},
    "panels": [
        text(1, "Trace in Jaeger",
             "**Open the trace for $application_ref:** [Jaeger search](http://localhost:16686/search?service=g1-loan-copilot"
             "&tags=%7B%22application_ref%22%3A%22$application_ref%22%7D)\n\n"
             "Every log line also has a **Trace** link that opens its span in Jaeger.", 0, 0),
        stat(2, "Failed bank calls for this application",
             'sum(count_over_time({job="copilot", application_ref="$application_ref", event="tool_call", level="WARNING"}[$__range]))',
             0, 3, w=8),
        stat(3, "Warnings and errors for this application",
             'sum(count_over_time({job="copilot", application_ref="$application_ref", level=~"WARNING|ERROR"}[$__range]))',
             8, 3, w=8),
        stat(4, "Decisions recorded",
             'sum(count_over_time({job="copilot", application_ref="$application_ref", event="decision"}[$__range]))',
             16, 3, w=8),
        logs(5, "Everything logged for this application", '{job="copilot", application_ref="$application_ref"} | json', 0, 7, h=14),
        stat(6, "Model cost for this application, INR",
             'sum(sum_over_time({job="copilot", application_ref="$application_ref", event="llm_call"} | json | unwrap cost_inr [$__range]))',
             0, 21, unit="currencyINR", no_value="0", red_at=100),
        stat(7, "Memo groundedness for this application",
             'avg(avg_over_time({job="copilot", application_ref="$application_ref", event="memo_grounding"} | json | unwrap groundedness_pct [$__range]))',
             6, 21, unit="percent", no_value="n/a", red_at=100),
        stat(8, "Policy citations verified for this application",
             'avg(avg_over_time({job="copilot", application_ref="$application_ref", event="policy_check"} | json | unwrap citation_pct [$__range]))',
             12, 21, unit="percent", no_value="n/a", red_at=100),
        stat(9, "Routed to a person for low confidence",
             'sum(count_over_time({job="copilot", application_ref="$application_ref", event="routing"} | json | route="LOW_CONFIDENCE" [$__range]))',
             18, 21),
    ],
}

# ---- queue overview: how many applications, and where they stand (counted per application, from the log)
DISTINCT_RUNS = 'count(sum by (application_ref) (count_over_time({job="copilot", event="run_start"}[$__range])))'


def distinct_decisions(pattern: str) -> str:
    return ('count(sum by (application_ref) (count_over_time({job="copilot", event="decision"} | json '
            f'| decision=~"{pattern}" [$__range])))')


queue = {
    "uid": "copilot-queue", "title": "Copilot queue overview", "tags": ["copilot", "queue"],
    "timezone": "browser", "editable": True, "schemaVersion": 39, "refresh": "1m",
    "time": {"from": "now-7d", "to": "now"},
    "description": ("Applications in the queue and their status, from the app's logs. An application is counted once it has "
                    "started a run; 'approved' and 'rejected' count the final underwriter decision; send-backs stay in process."),
    "templating": {"list": []},
    "panels": [
        stat(1, "Applications in the queue", DISTINCT_RUNS, 0, 0, w=6, red_at=10**9),
        stat(2, "Approved", distinct_decisions("APPROVE.*"), 6, 0, w=6, red_at=10**9),
        stat(3, "Rejected", distinct_decisions("REJECT"), 12, 0, w=6, red_at=10**9),
        stat(4, "Under process",
             f"{DISTINCT_RUNS} - ({distinct_decisions('APPROVE.*|REJECT')} or vector(0))", 18, 0, w=6, red_at=10**9),
        stat(5, "Sent back to intake", distinct_decisions("SEND_BACK"), 0, 4, w=6, red_at=10**9),
        stat(6, "Average turnaround, hours (submission to decision)",
             'avg(avg_over_time({job="copilot", event="decision"} | json | unwrap turnaround_hours [$__range]))',
             6, 4, w=6, unit="none", no_value="n/a", red_at=10**9),
        stat(7, "Decided within 72 hours (3 days)",
             'count(sum by (application_ref) (count_over_time({job="copilot", event="decision"} | json '
             '| turnaround_hours <= 72 [$__range])))', 12, 4, w=6, red_at=10**9),
        stat(8, "Decisions recorded", 'sum(count_over_time({job="copilot", event="decision"}[$__range]))', 18, 4, w=6,
             red_at=10**9),
        series(9, "Decisions per day, by outcome",
               'sum by (decision) (count_over_time({job="copilot", event="decision"} | json [1d]))', 0, 8, "{{decision}}"),
        series(10, "Average turnaround per day, hours, by outcome",
               'avg by (decision) (avg_over_time({job="copilot", event="decision"} | json | unwrap turnaround_hours [1d]))',
               12, 8, "{{decision}}", unit="none"),
        logs(11, "Recent decisions", '{job="copilot", event="decision"} | json', 0, 16, h=10),
    ],
}

OUT.mkdir(parents=True, exist_ok=True)
for name, doc in (("copilot-operations.json", operations), ("application-investigation.json", investigation),
                  ("copilot-queue.json", queue)):
    (OUT / name).write_text(json.dumps(doc, indent=2))
    print("wrote", name, "with", len(doc["panels"]), "panels")
