"""Wire contract for the bank's risk scorecard (services/mock_services POST /scorecard/score).

The scorecard takes exactly eight numbers, all computed in code. It refuses protected attributes and
location proxies by name (gender, religion, PIN code, city, address, ...), and so does this schema:
`extra="forbid"` means nothing else can be sent.
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ScoreFeatures(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bureau_score: int = Field(ge=300, le=900)              # credit bureau
    business_vintage_years: float = Field(ge=0, le=100)     # core banking relationship
    cheque_returns_12m: int = Field(ge=0, le=50)            # bank statements (code)
    turnover_variance_pct: float = Field(ge=0, le=100)      # GST vs bank credits (code)
    avg_balance_12m: int                                     # core banking
    requested_amount: int = Field(ge=1)                     # LOS
    annual_bank_credits: int = Field(ge=1)                  # bank statements (code)
    max_gst_filing_delay_days: int = Field(ge=0, le=365)    # GST returns (code)


class ScoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app_id: str
    customer_id: str
    features: ScoreFeatures


class ScoreReason(BaseModel):
    code: str
    text: str
    points: float


class ScoreResponse(BaseModel):
    app_id: str
    customer_id: str
    score: int = Field(ge=300, le=900)
    band: str
    reason_codes: list[ScoreReason]
    contributions: dict[str, float] = Field(default_factory=dict)
    scorecard_version: str
    input_hash: str
    scored_at: datetime
