"""Structured logs: one JSON object per line, with the trace id, and no personal data in free text."""
import json

import pytest

from loan_agents import logs, service
from loan_agents.common.settings import get_settings


@pytest.fixture
def app_log(workspace):
    logs.setup_logging()
    return get_settings().data_dir / "app.log"


def _lines(path):
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()] if path.exists() else []


def test_run_writes_json_lines_with_fields(app_log):
    service.start("LN-2026-0018")
    rows = _lines(app_log)
    assert rows, "no log lines written"
    assert all({"ts", "level", "msg", "trace_id"} <= set(r) for r in rows)
    nodes = [r for r in rows if r.get("event") == "node"]
    assert [r["node"] for r in nodes][:3] == ["load", "intake", "doc_intel"]
    assert all(isinstance(r["latency_ms"], int) for r in nodes)
    assert any(r.get("event") == "tool_call" and r["target"] == "Credit bureau" for r in rows)
    assert any(r.get("event") == "run_end" and r["application_ref"] == "LN-2026-0018" for r in rows)


def test_bank_failure_is_a_warning_with_details(app_log, services):
    from conftest import fault
    fault(services, "scorecard", {"mode": "error", "status_code": 503})
    try:
        service.start("LN-2026-0030")
    finally:
        fault(services, "scorecard", None)
    fails = [r for r in _lines(app_log) if r.get("event") == "tool_call" and r.get("ok") is False]
    assert fails and fails[0]["level"] == "WARNING"
    assert fails[0]["target"] == "Risk scorecard" and fails[0]["http_status"] == 503 and fails[0]["attempts"] == 3


def test_personal_data_is_masked_in_log_text(app_log):
    logs.setup_logging()
    import logging
    logging.getLogger("test").warning("account 50200012344417 and phone +91 98450 12345")
    text = app_log.read_text()
    assert "50200012344417" not in text and "98450 12345" not in text
