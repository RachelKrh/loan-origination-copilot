"""Loop guardrails enforced in code: max steps, max tool calls, token budget, request timeout."""
from __future__ import annotations

import time

from loan_agents.common.settings import get_settings


class LimitExceeded(RuntimeError):
    def __init__(self, limit: str, value, cap):
        super().__init__(f"{limit} limit exceeded ({value} > {cap})")
        self.limit, self.value, self.cap = limit, value, cap


def check(state: dict) -> None:
    s = get_settings()
    steps = state.get("steps", 0)
    if steps > s.max_steps:
        raise LimitExceeded("max_steps", steps, s.max_steps)
    calls = sum((state.get("tool_calls") or {}).values())
    if calls > s.max_tool_calls:
        raise LimitExceeded("max_tool_calls", calls, s.max_tool_calls)
    tokens = state.get("llm_tokens", 0)
    if tokens > s.max_llm_tokens:
        raise LimitExceeded("max_llm_tokens", tokens, s.max_llm_tokens)
    started = state.get("started_at")
    if started and time.time() - started > s.request_timeout_s:
        raise LimitExceeded("request_timeout_s", round(time.time() - started, 1), s.request_timeout_s)
