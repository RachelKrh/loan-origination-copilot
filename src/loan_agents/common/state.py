"""LangGraph orchestrator state."""
from __future__ import annotations

import operator
from typing import Annotated, Literal, TypedDict

from loan_agents.common.models import (
    ApplicationInfo,
    AuditEvent,
    CreditMemo,
    GuardrailResult,
    HumanDecision,
    IntakeResult,
    IntelligenceResult,
    LosWriteResult,
    PolicyResult,
    ScorecardResult,
    StoredDocument,
)

FlowStatus = Literal[
    "RUNNING",
    "AWAITING_APPLICANT",
    "AWAITING_UNDERWRITER",
    "WRITTEN_TO_LOS",
    "NEEDS_HUMAN",
    "FAILED",
]


class OrchestratorState(TypedDict, total=False):
    application_ref: str
    round: int
    application: ApplicationInfo
    documents: list[StoredDocument]
    intake: IntakeResult
    intelligence: IntelligenceResult
    policy: PolicyResult
    scorecard: ScorecardResult
    credit_memo: CreditMemo
    memo_history: list[CreditMemo]
    human_decision: HumanDecision
    los_result: LosWriteResult
    status: FlowStatus
    steps: int
    tool_calls: dict[str, int]
    llm_tokens: int
    started_at: float          # wall-clock start of the current invocation (request timeout)
    pending_documents: list[str]  # file paths uploaded by staff for the next intake round
    status_reason: str
    routing: dict              # confidence routing: route, score, reasons, components
    guardrails: Annotated[list[GuardrailResult], operator.add]
    errors: Annotated[list[str], operator.add]
    audit_log: Annotated[list[AuditEvent], operator.add]
