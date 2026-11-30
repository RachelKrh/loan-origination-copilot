"""Traceability for the copilot: one trace per run, one span per node, LLM call and tool call.

Everything stays on this machine by default: finished spans are appended to var/traces.jsonl (one JSON line
per span, with the application reference, round, status and latency). No prompt text or document content is
recorded in spans; only identifiers, versions, counts and timings. Audit events carry the trace id, so an
audit line can be followed to its span.

Set OTEL_EXPORTER_OTLP_ENDPOINT to also send spans to an OpenTelemetry collector (for example a self-hosted
Jaeger or Langfuse). Only do that if the destination is approved for this data (CLAUDE.md rule 4).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import Status, StatusCode

from loan_agents.common.settings import get_settings

log = logging.getLogger("loan_agents.trace")
_setup_done = False
_lock = threading.Lock()
SERVICE = "g1-loan-copilot"


class JsonlSpanExporter(SpanExporter):
    """Appends each finished span to var/traces.jsonl. Local only."""

    def __init__(self, path_fn) -> None:
        self._path_fn = path_fn          # resolved on every export, so the data directory can change
        self._lock = threading.Lock()

    def export(self, spans) -> SpanExportResult:
        path = self._path_fn()
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, path.open("a", encoding="utf-8") as f:
            for s in spans:
                f.write(json.dumps(_record(s), default=str) + "\n")
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None


def _record(s: ReadableSpan) -> dict:
    ctx = s.get_span_context()
    parent = s.parent.span_id if s.parent else None
    return {
        "trace_id": format(ctx.trace_id, "032x"), "span_id": format(ctx.span_id, "016x"),
        "parent_id": format(parent, "016x") if parent else None, "name": s.name,
        "start": s.start_time / 1e9, "duration_ms": round((s.end_time - s.start_time) / 1e6, 1),
        "status": s.status.status_code.name.lower(), "attributes": dict(s.attributes or {}),
        "events": [e.name for e in s.events],
    }


def read_spans() -> list[dict]:
    """Finished spans from var/traces.jsonl, oldest first."""
    path = get_settings().data_dir / "traces.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def setup() -> None:
    """Install the tracer provider once per process."""
    global _setup_done
    from loan_agents.logs import setup_logging
    setup_logging()
    with _lock:
        if _setup_done:
            return
        provider = TracerProvider(resource=Resource.create({"service.name": SERVICE}))
        provider.add_span_processor(SimpleSpanProcessor(JsonlSpanExporter(lambda: get_settings().data_dir / "traces.jsonl")))
        endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
        if endpoint:
            try:
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
                provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
                log.info("sending spans to %s", endpoint)
            except ImportError:
                log.warning("OTEL_EXPORTER_OTLP_ENDPOINT is set but the OTLP exporter package is not installed")
        trace.set_tracer_provider(provider)
        _setup_done = True


def tracer() -> trace.Tracer:
    setup()
    return trace.get_tracer("loan_agents")


def current_trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None


@contextmanager
def span(name: str, **attributes) -> Iterator[trace.Span]:
    """A span that records errors. Attributes must not contain document text or personal data.

    Durations come from a monotonic clock: the wall clock can step backwards (for example when a container
    VM resyncs its time), which would otherwise give negative durations.
    """
    start_ns = time.time_ns()
    mono0 = time.monotonic_ns()
    with tracer().start_as_current_span(name, start_time=start_ns, end_on_exit=False,
                                        record_exception=False, set_status_on_exception=False) as s:
        for k, v in attributes.items():
            if v is not None:
                s.set_attribute(k, v if isinstance(v, (str, int, float, bool)) else str(v))
        try:
            yield s
        except Exception as e:
            if type(e).__name__ not in ("GraphInterrupt", "GraphBubbleUp"):   # a pause for a person, not a failure
                s.record_exception(e)
                s.set_status(Status(StatusCode.ERROR, type(e).__name__))
            raise
        finally:
            s.end(end_time=start_ns + (time.monotonic_ns() - mono0))
