"""Deadline-aware resilient HTTP calls for enterprise APIs.

- Separate connect / read timeouts, plus an overall deadline per call.
- Retries only retryable failures (timeout, connection, 5xx, 429), with
  exponential backoff + jitter; honours Retry-After; never sleeps past the deadline.
- Non-retryable failures (4xx, malformed body) fail fast.
- Per-service circuit breaker so a dead dependency fails fast.
- Never raises for dependency failure: returns a typed CallOutcome.
"""
from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from loan_agents.common.models import ScorecardErrorType as ErrType


@dataclass
class RetryPolicy:
    connect_timeout_s: float = 3.0
    read_timeout_s: float = 10.0
    deadline_s: float = 45.0
    max_attempts: int = 3
    backoff_base_s: float = 0.5
    backoff_cap_s: float = 8.0
    max_retry_after_s: float = 10.0


class CircuitBreaker:
    """Opens after `threshold` consecutive failures; half-opens after `cooldown_s`."""

    def __init__(self, threshold: int = 5, cooldown_s: float = 60.0) -> None:
        self.threshold, self.cooldown_s = threshold, cooldown_s
        self._failures = 0
        self._opened_at: float | None = None
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            if self._opened_at is None:
                return True
            if time.monotonic() - self._opened_at >= self.cooldown_s:
                return True  # half-open: let one probe through
            return False

    def record_success(self) -> None:
        with self._lock:
            self._failures, self._opened_at = 0, None

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= self.threshold:
                self._opened_at = time.monotonic()

    @property
    def is_open(self) -> bool:
        return not self.allow()


@dataclass
class Attempt:
    n: int
    outcome: str
    http_status: int | None
    elapsed_ms: int


@dataclass
class CallOutcome:
    ok: bool
    response: httpx.Response | None = None
    json: Any = None
    error_type: ErrType | None = None
    message: str = ""
    last_http_status: int | None = None
    attempts: list[Attempt] = field(default_factory=list)
    elapsed_ms: int = 0
    deadline_at: float = 0.0  # time.monotonic() deadline, for follow-up polling


class _Fatal(Exception):
    def __init__(self, err: ErrType, msg: str, status: int | None = None):
        self.err, self.msg, self.status = err, msg, status


def _backoff(policy: RetryPolicy, attempt: int) -> float:
    base = min(policy.backoff_base_s * 2 ** (attempt - 1), policy.backoff_cap_s)
    return base + random.uniform(0, base / 2)


def call(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    policy: RetryPolicy,
    breaker: CircuitBreaker | None = None,
    accept_202: bool = False,
    **kwargs: Any,
) -> CallOutcome:
    start = time.monotonic()
    deadline = start + policy.deadline_s
    out = CallOutcome(ok=False, deadline_at=deadline)

    def finish(**kw) -> CallOutcome:
        for k, v in kw.items():
            setattr(out, k, v)
        out.elapsed_ms = int((time.monotonic() - start) * 1000)
        return out

    if breaker and not breaker.allow():
        return finish(error_type=ErrType.CIRCUIT_OPEN, message="circuit open; dependency failing")

    for n in range(1, policy.max_attempts + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0.05:
            out.error_type = out.error_type or ErrType.TIMEOUT
            out.message = out.message or "overall deadline exceeded"
            break
        timeout = httpx.Timeout(
            connect=min(policy.connect_timeout_s, remaining),
            read=min(policy.read_timeout_s, remaining),
            write=min(policy.read_timeout_s, remaining),
            pool=min(policy.connect_timeout_s, remaining),
        )
        t0 = time.monotonic()
        retry_after: float | None = None
        try:
            resp = client.request(method, url, timeout=timeout, **kwargs)
            status = resp.status_code
            ms = int((time.monotonic() - t0) * 1000)
            if 200 <= status < 300 and not (status == 202 and not accept_202):
                try:
                    body = resp.json()
                except ValueError as e:
                    raise _Fatal(ErrType.INVALID_RESPONSE, f"non-JSON body: {e}", status)
                out.attempts.append(Attempt(n, "ok", status, ms))
                if breaker:
                    breaker.record_success()
                return finish(ok=True, response=resp, json=body, last_http_status=status,
                              error_type=None, message="")
            if status == 429:
                out.attempts.append(Attempt(n, "rate_limited", status, ms))
                out.error_type, out.message, out.last_http_status = ErrType.RATE_LIMITED, "429", status
                try:
                    retry_after = min(float(resp.headers.get("Retry-After", "1")), policy.max_retry_after_s)
                except ValueError:
                    retry_after = 1.0
            elif status >= 500:
                out.attempts.append(Attempt(n, "http_5xx", status, ms))
                out.error_type, out.message, out.last_http_status = ErrType.HTTP_5XX, resp.text[:200], status
            else:
                raise _Fatal(ErrType.VALIDATION_ERROR, resp.text[:300], status)
        except _Fatal as f:
            out.attempts.append(Attempt(n, f.err.value.lower(), f.status, int((time.monotonic() - t0) * 1000)))
            # Our bug / bad payload, not an outage: don't trip the breaker.
            return finish(error_type=f.err, message=f.msg, last_http_status=f.status)
        except httpx.TimeoutException as e:
            out.attempts.append(Attempt(n, "timeout", None, int((time.monotonic() - t0) * 1000)))
            out.error_type, out.message = ErrType.TIMEOUT, f"{type(e).__name__}"
        except httpx.TransportError as e:
            out.attempts.append(Attempt(n, "connection", None, int((time.monotonic() - t0) * 1000)))
            out.error_type, out.message = ErrType.CONNECTION, f"{type(e).__name__}: {e}"[:200]

        if n == policy.max_attempts:
            break
        wait = retry_after if retry_after is not None else _backoff(policy, n)
        remaining = deadline - time.monotonic()
        if wait >= remaining:
            break  # no point sleeping past the deadline
        time.sleep(wait)

    if breaker:
        breaker.record_failure()
    return finish()
