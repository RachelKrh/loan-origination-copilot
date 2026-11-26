"""API-key check and fault injection, shared by all three mock services."""
import os
import secrets
import time
from dataclasses import dataclass, replace

from fastapi import Header, HTTPException

SERVICES = ("los", "bureau", "core_banking", "scorecard")


def require_api_key(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> None:
    expected = os.environ.get("MOCK_API_KEY", "dev-key")
    if not x_api_key or not secrets.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=401, detail="Missing or invalid X-API-Key")


@dataclass
class Fault:
    mode: str = "none"          # none | latency | error | timeout
    delay_ms: int = 0
    status_code: int = 503
    remaining: int | None = None  # None = until cleared, otherwise number of requests left


_faults: dict[str, Fault] = {s: Fault() for s in SERVICES}


def get_faults() -> dict[str, Fault]:
    return {s: replace(f) for s, f in _faults.items()}


def set_fault(service: str, fault: Fault) -> None:
    _faults[service] = fault


def clear_faults() -> None:
    for s in SERVICES:
        _faults[s] = Fault()


def _parse_header(value: str) -> Fault:
    """X-Mock-Fault: latency:3000 | error:503 | timeout | timeout:2000"""
    kind, _, arg = value.partition(":")
    kind = kind.strip().lower()
    if kind == "latency":
        return Fault("latency", delay_ms=int(arg or 2000))
    if kind == "error":
        return Fault("error", status_code=int(arg or 503))
    if kind == "timeout":
        return Fault("timeout", delay_ms=int(arg or 30000))
    raise HTTPException(status_code=422, detail="X-Mock-Fault must be latency:<ms>, error:<code> or timeout[:<ms>]")


def _consume(service: str) -> Fault:
    f = _faults[service]
    if f.mode == "none":
        return f
    active = replace(f)
    if f.remaining is not None:
        f.remaining -= 1
        if f.remaining <= 0:
            _faults[service] = Fault()
    return active


def fault_dependency(service: str):
    """Per-request fault from the X-Mock-Fault header, otherwise the sticky fault set via /admin/faults."""
    def dep(x_mock_fault: str | None = Header(default=None, alias="X-Mock-Fault")) -> None:
        f = _parse_header(x_mock_fault) if x_mock_fault else _consume(service)
        if f.mode == "latency":
            time.sleep(f.delay_ms / 1000)
        elif f.mode == "timeout":
            time.sleep(f.delay_ms / 1000)
            raise HTTPException(status_code=504, detail="Injected timeout")
        elif f.mode == "error":
            raise HTTPException(status_code=f.status_code, detail="Injected fault")
    return dep
