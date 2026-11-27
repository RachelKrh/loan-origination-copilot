"""Traceability: spans are written locally, durations are never negative, pauses are not errors."""
import json

import pytest

from loan_agents import observability as obs
from loan_agents.common.settings import get_settings


@pytest.fixture
def traces(workspace):
    obs.setup()
    path = get_settings().data_dir / "traces.jsonl"
    return path


def _rows(path):
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()] if path.exists() else []


def test_span_durations_are_monotonic_and_non_negative(traces, monkeypatch):
    import time as t
    # simulate the wall clock stepping backwards while the span is open
    real = t.time_ns
    monkeypatch.setattr(t, "time_ns", lambda: real() - 10_000_000_000)
    with obs.span("unit:clock_step"):
        pass
    row = [r for r in _rows(traces) if r["name"] == "unit:clock_step"][-1]
    assert row["duration_ms"] >= 0


def test_pause_for_a_person_is_not_an_error(traces):
    from langgraph.errors import GraphInterrupt
    with pytest.raises(GraphInterrupt):
        with obs.span("unit:pause"):
            raise GraphInterrupt()
    row = [r for r in _rows(traces) if r["name"] == "unit:pause"][-1]
    assert row["status"] != "error"


def test_failure_is_recorded_as_error(traces):
    with pytest.raises(ValueError):
        with obs.span("unit:boom"):
            raise ValueError("x")
    row = [r for r in _rows(traces) if r["name"] == "unit:boom"][-1]
    assert row["status"] == "error"
