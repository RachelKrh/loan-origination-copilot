"""Risk scorecard tool client. Always returns a ScorecardResult; never a default or estimated score.

Retries timeouts, connection errors, 5xx and 429 with backoff (3 attempts, overall deadline), then
returns UNAVAILABLE. A 422 (the scorecard rejected the inputs) is not retried.
"""
from __future__ import annotations

import httpx
from pydantic import ValidationError

from loan_agents.common.models import ReasonCode, ScorecardError, ScorecardErrorType, ScorecardResult
from loan_agents.common.settings import get_settings
from loan_agents.scorecard.schemas import ScoreFeatures, ScoreRequest, ScoreResponse
from loan_agents.tools.http import CircuitBreaker, RetryPolicy, call

SCORECARD_BREAKER = CircuitBreaker(threshold=5, cooldown_s=60)


def default_policy() -> RetryPolicy:
    s = get_settings()
    return RetryPolicy(connect_timeout_s=s.scorecard_connect_timeout_s, read_timeout_s=s.scorecard_read_timeout_s,
                       deadline_s=s.scorecard_deadline_s, max_attempts=s.scorecard_max_attempts)


class ScorecardClient:
    def __init__(self, base_url: str | None = None, api_key: str | None = None,
                 policy: RetryPolicy | None = None, breaker: CircuitBreaker | None = None) -> None:
        s = get_settings()
        self.base_url = (base_url or s.scorecard_base_url).rstrip("/")
        self.headers = {"X-API-Key": api_key or s.mock_api_key}
        self.policy = policy or default_policy()
        self.breaker = breaker if breaker is not None else SCORECARD_BREAKER

    def score(self, app_id: str, customer_id: str, features: dict, request_id: str) -> ScorecardResult:
        feats = ScoreFeatures.model_validate(features)
        req = ScoreRequest(app_id=app_id, customer_id=customer_id, features=feats)
        sent = feats.model_dump()
        with httpx.Client(base_url=self.base_url, headers=self.headers) as http:
            out = call(http, "POST", "/scorecard/score", policy=self.policy, breaker=self.breaker,
                       json=req.model_dump(mode="json"), headers={"Idempotency-Key": request_id})
        attempts = len(out.attempts)
        if not out.ok:
            return self._unavailable(request_id, out.error_type or ScorecardErrorType.CONNECTION, attempts,
                                     out.elapsed_ms, out.last_http_status, out.message, sent)
        try:
            resp = ScoreResponse.model_validate(out.json)
        except ValidationError as e:
            return self._unavailable(request_id, ScorecardErrorType.INVALID_RESPONSE, attempts, out.elapsed_ms,
                                     out.last_http_status, str(e)[:300], sent)
        if resp.app_id != app_id:
            return self._unavailable(request_id, ScorecardErrorType.INVALID_RESPONSE, attempts, out.elapsed_ms,
                                     out.last_http_status, "app_id mismatch in scorecard response", sent)
        return ScorecardResult(
            status="SCORED", request_id=request_id, score=resp.score, risk_band=resp.band,
            reason_codes=[ReasonCode(code=r.code, description=r.text, points=r.points) for r in resp.reason_codes],
            contributions=resp.contributions, scorecard_version=resp.scorecard_version,
            input_hash=resp.input_hash, features=sent)

    @staticmethod
    def _unavailable(request_id, err, attempts, elapsed_ms, status, msg, sent) -> ScorecardResult:
        return ScorecardResult(status="UNAVAILABLE", request_id=request_id, features=sent,
                               error=ScorecardError(type=err, attempts=attempts, elapsed_ms=elapsed_ms,
                                                    last_http_status=status, message=str(msg)[:300]))
