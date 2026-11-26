"""Adapters for the bank systems in services/mock_services (LOS, credit bureau, core banking).

Agents never call URLs directly; they get only these typed functions (allow-list in registry.py).
Swapping the mocks for real endpoints is a config change (base URLs + API key).
"""
from __future__ import annotations

import httpx

from loan_agents.common.settings import get_settings
from loan_agents.tools.http import CallOutcome, CircuitBreaker, RetryPolicy, call

BREAKERS = {name: CircuitBreaker() for name in ("bureau", "core_banking", "los")}
READ_POLICY = RetryPolicy(connect_timeout_s=3, read_timeout_s=8, deadline_s=20, max_attempts=3)
WRITE_POLICY = RetryPolicy(connect_timeout_s=3, read_timeout_s=10, deadline_s=30, max_attempts=3)


def _client(base_url: str) -> httpx.Client:
    return httpx.Client(base_url=base_url.rstrip("/"), headers={"X-API-Key": get_settings().mock_api_key})


def los_get_application(app_id: str) -> CallOutcome:
    with _client(get_settings().los_base_url) as c:
        return call(c, "GET", f"/los/applications/{app_id}", policy=READ_POLICY, breaker=BREAKERS["los"])


def los_list_applications(limit: int = 200) -> CallOutcome:
    with _client(get_settings().los_base_url) as c:
        return call(c, "GET", f"/los/applications?limit={limit}", policy=READ_POLICY, breaker=BREAKERS["los"])


def bureau_score(customer_id: str) -> CallOutcome:
    with _client(get_settings().bureau_base_url) as c:
        return call(c, "GET", f"/bureau/scores/{customer_id}", policy=READ_POLICY, breaker=BREAKERS["bureau"])


def core_banking_accounts(customer_id: str) -> CallOutcome:
    with _client(get_settings().core_banking_base_url) as c:
        return call(c, "GET", f"/core-banking/customers/{customer_id}/accounts", policy=READ_POLICY,
                    breaker=BREAKERS["core_banking"])


def core_banking_kyc(customer_id: str) -> CallOutcome:
    with _client(get_settings().core_banking_base_url) as c:
        return call(c, "GET", f"/core-banking/customers/{customer_id}/kyc", policy=READ_POLICY,
                    breaker=BREAKERS["core_banking"])


def los_write_decision(app_id: str, payload: dict, idempotency_key: str) -> CallOutcome:
    with _client(get_settings().los_base_url) as c:
        return call(c, "POST", f"/los/applications/{app_id}/decision", policy=WRITE_POLICY,
                    breaker=BREAKERS["los"], json=payload, headers={"Idempotency-Key": idempotency_key})


def los_get_decision(app_id: str) -> CallOutcome:
    with _client(get_settings().los_base_url) as c:
        return call(c, "GET", f"/los/applications/{app_id}/decision", policy=READ_POLICY, breaker=BREAKERS["los"])


def los_update_stage(app_id: str, stage: str) -> CallOutcome:
    """Status sync only (never a credit decision): keeps the LOS pipeline stage in step with the copilot."""
    with _client(get_settings().los_base_url) as c:
        return call(c, "PATCH", f"/los/applications/{app_id}/stage", policy=READ_POLICY, breaker=BREAKERS["los"],
                    json={"stage": stage})


# --------------------------------------------------------------------------- demo controls (not agent tools)
SERVICES = ("los", "bureau", "core_banking", "scorecard")


def set_fault(service: str, spec: str, remaining: int | None = None) -> dict:
    """spec: clear | 500 | 503 | timeout[:ms] | latency[:ms]   (mock_services /admin/faults)."""
    with _client(get_settings().los_base_url) as c:
        if spec == "clear":
            r = c.delete("/admin/faults")
        else:
            if spec.startswith("latency"):
                body = {"mode": "latency", "delay_ms": int(spec.partition(":")[2] or 3000)}
            elif spec.startswith("timeout"):
                body = {"mode": "timeout", "delay_ms": int(spec.partition(":")[2] or 12000)}
            else:
                body = {"mode": "error", "status_code": int(spec)}
            if remaining:
                body["remaining"] = remaining
            r = c.put(f"/admin/faults/{service}", json=body)
        r.raise_for_status()
        return r.json()


def get_faults() -> dict:
    with _client(get_settings().los_base_url) as c:
        r = c.get("/admin/faults")
        r.raise_for_status()
        return r.json()


def reset_mocks() -> None:
    with _client(get_settings().los_base_url) as c:
        c.post("/admin/reset").raise_for_status()
