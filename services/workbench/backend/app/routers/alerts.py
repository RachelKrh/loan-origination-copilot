"""Alert receiver for Grafana alert rules (docker/observability/grafana/provisioning/alerting).

Grafana posts each firing or resolved alert here. The receiver:
  - requires the shared bearer token (ALERTS_WEBHOOK_TOKEN); anything else gets 401;
  - writes one structured log line per alert (event=alert), so the alert is searchable in Loki;
  - updates dependency_health, so the Quality & trust screen lists the alert until it resolves.
"""
import logging
import os
import secrets

from fastapi import APIRouter, Header, HTTPException, Request

from .. import db

router = APIRouter(prefix="/api/alerts", tags=["Alerts"])
log = logging.getLogger("loan_agents.alerts")  # the app's JSON log handlers ship it to Loki


@router.post("/webhook")
async def webhook(request: Request, authorization: str | None = Header(default=None)):
    expected = os.environ.get("ALERTS_WEBHOOK_TOKEN", "")
    if not expected or not secrets.compare_digest(authorization or "", f"Bearer {expected}"):
        raise HTTPException(status_code=401, detail="alert webhook token missing or wrong")
    body = await request.json()
    alerts = body.get("alerts") or []
    for a in alerts:
        name = (a.get("labels") or {}).get("alertname", "unknown")
        state = "resolved" if a.get("status") == "resolved" else "firing"
        summary = ((a.get("annotations") or {}).get("summary") or "")[:200]
        log.log(logging.WARNING if state == "firing" else logging.INFO,
                "alert %s %s", name, state,
                extra={"event": "alert", "alertname": name, "alert_state": state, "reasons": [summary]})
        with db.write() as c:
            c.execute("INSERT INTO dependency_health (service, p95_ms, status, message) VALUES (?, NULL, ?, ?)",
                      (f"alert:{name}", "degraded" if state == "firing" else "ok", summary or state))
    return {"received": len(alerts)}
