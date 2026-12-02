"""Structured application logs: one JSON object per line, written to stdout and to var/app.log.

Each line carries the trace_id of the active span, so a log line can be followed to its trace in Jaeger.
Free text passes through the PII masker before it is written (the same rule as the audit log), and
fields are restricted to identifiers, versions, counts, statuses and timings.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import sys
import threading
from datetime import datetime, timezone

from loan_agents.common.settings import get_settings
from loan_agents.guardrails.pii import find_pii, mask

# structured fields a log call may pass with extra={...}; anything else is dropped
FIELDS = ("event", "application_ref", "round", "step", "node", "tool", "target", "ok", "http_status",
          "attempts", "error_type", "latency_ms", "status", "decision", "approver", "outcome", "model",
          "turnaround_hours",
          "prompt_version", "fallback", "tokens", "cost_inr", "attempts", "memo_status", "groundedness_pct",
          "items_total", "items_ungrounded", "citations_total", "citations_unverified", "citation_pct",
          "recommendation", "route", "score", "reasons", "alertname", "alert_state")
_lock = threading.Lock()
_done = False
_application: contextvars.ContextVar[str | None] = contextvars.ContextVar("application_ref", default=None)


@contextlib.contextmanager
def application_context(ref: str):
    """Every log line written inside this block carries the application id (so one application can be
    filtered out of the log, including bank-call lines that do not know the application themselves)."""
    token = _application.set(ref)
    try:
        yield
    finally:
        _application.reset(token)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        from loan_agents.observability import current_trace_id
        msg = record.getMessage()
        if find_pii(msg):
            msg, _ = mask(msg)
        doc = {"ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
               "level": record.levelname, "logger": record.name, "msg": msg, "trace_id": current_trace_id()}
        for f in FIELDS:
            if hasattr(record, f):
                doc[f] = getattr(record, f)
        if "application_ref" not in doc and _application.get():
            doc["application_ref"] = _application.get()
        if record.exc_info:
            text = self.formatException(record.exc_info)[-1500:]
            doc["exc"] = mask(text)[0] if find_pii(text) else text
        return json.dumps(doc, default=str, ensure_ascii=False)


class DataDirFileHandler(logging.Handler):
    """Appends to var/app.log, resolving the data directory on each write."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            path = get_settings().data_dir / "app.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(self.format(record) + "\n")
        except Exception:  # noqa: BLE001 - logging must never break a run
            self.handleError(record)


def setup_logging() -> None:
    """Install the JSON handlers once per process. Quiet the HTTP client libraries."""
    global _done
    with _lock:
        if _done:
            return
        fmt = JsonFormatter()
        out = logging.StreamHandler(sys.stdout)
        out.setFormatter(fmt)
        fh = DataDirFileHandler()
        fh.setFormatter(fmt)
        root = logging.getLogger()
        root.handlers = [out, fh]
        root.setLevel(logging.INFO)
        for name in ("httpx", "httpcore", "openai", "urllib3"):
            logging.getLogger(name).setLevel(logging.WARNING)
        _done = True
