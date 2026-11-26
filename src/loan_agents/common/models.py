"""Shared contracts between agents, tools and the orchestrator.

Rule: nothing in these models may hold raw PII. Personal identifiers are
replaced by tokens (PERSON_1, ADDR_1, ...) in the Document Store; account
numbers are kept as last-4 only; GSTIN is kept as a hash.
"""
from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


# --------------------------------------------------------------------------- #
# Application input
# --------------------------------------------------------------------------- #
class Constitution(str, Enum):
    PROPRIETORSHIP = "proprietorship"
    PARTNERSHIP = "partnership"
    LLP = "llp"
    PVT_LTD = "pvt_ltd"


class ApplicationInfo(BaseModel):
    """Facts from the LOS application record. Internal references only, no personal identifiers."""
    application_ref: str                     # LOS app_id, e.g. LN-2026-0018
    customer_id: str                         # tokenised customer id, e.g. CUST-0018
    business_name: str
    product: str = "working_capital_loan"
    requested_amount: float = Field(gt=0, description="INR")
    tenor_months: int = 12
    purpose: str = "working capital"
    submitted_at: str | None = None
    constitution: Constitution | None = None  # derived from the KYC documents by Intake


# --------------------------------------------------------------------------- #
# Document Store
# --------------------------------------------------------------------------- #
class ExtractionMethod(str, Enum):
    PDF_TEXT = "pdf_text"
    OCR = "ocr"
    VISION = "vision"
    DOCX = "docx"
    XLSX = "xlsx"


class StoredDocument(BaseModel):
    doc_id: str
    filename: str
    mime: str
    sha256: str
    pages: int = 1
    text: str = Field(default="", description="PII-masked text")
    tables: list[list[list[str]]] = Field(default_factory=list)
    extraction_method: ExtractionMethod
    ocr_confidence: float | None = None
    injection_suspected: bool = False
    injection_matches: list[str] = Field(default_factory=list)
    pii_masked: dict[str, int] = Field(default_factory=dict)  # kind -> count masked
    needs_human_review: bool = False
    round: int = 1
    source_file: str | None = None  # original upload, relative to DATA_DIR (restricted viewing)
    # Deterministic field extraction (R3's label/pattern extractor). Values are code-extracted from the
    # raw text; GSTINs and addresses are kept only as keyed fingerprints, account numbers as last 4.
    fields: dict = Field(default_factory=dict)
    extractor_doc_type: str | None = None


# --------------------------------------------------------------------------- #
# 1. Intake
# --------------------------------------------------------------------------- #
class DocClassification(BaseModel):
    doc_id: str
    doc_type: str  # key from config/doc_types.yaml, or UNKNOWN
    confidence: float = Field(ge=0, le=1)
    period_from: date | None = None
    period_to: date | None = None
    reasoning: str = ""
    needs_human_review: bool = False
    method: str = "rules"  # rules | llm | unreadable | unclassified
    evidence: list[str] = Field(default_factory=list)  # matched keywords (rules) or model name (llm)


class ChecklistStatus(str, Enum):
    PRESENT = "present"
    MISSING = "missing"
    INSUFFICIENT = "insufficient"


class ChecklistItemResult(BaseModel):
    item_id: str
    label: str
    mandatory: bool
    status: ChecklistStatus
    matched_doc_ids: list[str] = Field(default_factory=list)
    detail: str = ""


class IntakeResult(BaseModel):
    classifications: list[DocClassification]
    checklist: list[ChecklistItemResult]
    has_blocking_gaps: bool
    applicant_request_draft: str | None = None  # document request only, staff-reviewed


# --------------------------------------------------------------------------- #
# 2. Document Intelligence
# --------------------------------------------------------------------------- #
class Severity(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class CrossCheckFlag(BaseModel):
    rule: str
    severity: Severity
    detail: str
    evidence_doc_ids: list[str] = Field(default_factory=list)


class IntelligenceMetrics(BaseModel):
    """All values computed in code, never by an LLM. None = not computable."""
    bank_months_covered: int | None = None
    bank_credits_total: float | None = None          # sum of credits in the statements supplied
    annual_bank_credits: float | None = None         # annualised from the months supplied
    avg_monthly_credits: float | None = None
    avg_closing_balance: float | None = None
    min_closing_balance: float | None = None
    cheque_returns: int | None = None                # returns/bounces in the statement window
    emi_debits: int | None = None
    balance_continuity_ok: bool | None = None
    gst_quarters_filed: int | None = None
    gst_turnover_fy: float | None = None             # FY2025-26, sum of the quarters
    gst_q4_turnover: float | None = None
    max_gst_filing_delay_days: int | None = None
    itr_turnover_ay: dict[str, float] = Field(default_factory=dict)
    itr_net_profit_ay: dict[str, float] = Field(default_factory=dict)
    itr_turnover_latest: float | None = None
    net_profit_margin_pct: float | None = None
    turnover_growth_pct: float | None = None
    gst_vs_bank_q4_pct: float | None = None           # GST Q4 taxable value vs Jan-Mar bank credits
    itr_vs_gst_pct: float | None = None               # latest ITR turnover vs FY GST turnover
    vintage_years: float | None = None                # from incorporation / registration documents
    identity_consistent: bool | None = None           # GSTIN and legal name match across documents
    address_consistent: bool | None = None
    registration_dates_consistent: bool | None = None
    relationship_years: float | None = None           # core banking
    avg_balance_12m_core: float | None = None         # core banking
    kyc_status: str | None = None                     # core banking


class IntelligenceResult(BaseModel):
    metrics: IntelligenceMetrics
    flags: list[CrossCheckFlag] = Field(default_factory=list)
    core_banking: dict | None = None
    narrative: str = ""


# --------------------------------------------------------------------------- #
# 3. Policy
# --------------------------------------------------------------------------- #
class RuleStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    REFER = "REFER"
    NOT_EVALUABLE = "NOT_EVALUABLE"


class RuleSeverity(str, Enum):
    HARD_REJECT = "hard_reject"
    REFER = "refer"
    INFO = "info"


class PolicyChunk(BaseModel):
    """Contract with R3's RAG service (services/policy_rag)."""
    text: str
    source_doc: str
    clause_id: str
    section_title: str = ""
    version: str = ""
    effective_date: date | None = None
    page: int | None = None
    page_end: int | None = None
    chunk_id: str | None = None
    score: float = 0.0


class PolicyFinding(BaseModel):
    rule_id: str
    description: str
    status: RuleStatus
    severity: RuleSeverity
    actual: float | str | bool | None = None
    threshold: float | str | bool | None = None
    clause_ref: str
    clause_id: str | None = None
    clause_source: str | None = None
    policy_version: str | None = None
    quoted_text: str | None = None
    clause_text: str | None = None  # the retrieved passage of the clause, for highlighting
    section_title: str | None = None  # e.g. "15.3 Red flags in bank and GST data"
    chunk_id: str | None = None
    retrieval_score: float | None = None
    page: int | None = None
    citation_verified: bool = False
    explanation: str = ""
    query: str = ""                  # retrieval words for this rule (config/policy_rules.yaml)


class Recommendation(str, Enum):
    ELIGIBLE = "ELIGIBLE"
    REFER = "REFER"
    REJECT = "REJECT"


class PolicyResult(BaseModel):
    recommendation: Recommendation
    findings: list[PolicyFinding]
    bureau: dict | None = None
    assessed_limit: float | None = None
    policy_version: str | None = None
    retriever: str = ""  # which RAG backend answered (remote / embeddings / lexical)


# --------------------------------------------------------------------------- #
# 4. Risk Scorecard (tool)
# --------------------------------------------------------------------------- #
class ScorecardErrorType(str, Enum):
    TIMEOUT = "TIMEOUT"
    CONNECTION = "CONNECTION"
    HTTP_5XX = "HTTP_5XX"
    RATE_LIMITED = "RATE_LIMITED"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    INVALID_RESPONSE = "INVALID_RESPONSE"
    CIRCUIT_OPEN = "CIRCUIT_OPEN"


class ScorecardError(BaseModel):
    type: ScorecardErrorType
    attempts: int
    elapsed_ms: int
    last_http_status: int | None = None
    message: str = ""


class ReasonCode(BaseModel):
    code: str
    description: str
    points: float | None = None              # points this factor took off the score


class ScorecardResult(BaseModel):
    status: Literal["SCORED", "UNAVAILABLE"]
    request_id: str
    score: int | None = None
    risk_band: str | None = None             # Low / Medium / High
    reason_codes: list[ReasonCode] = Field(default_factory=list)
    contributions: dict[str, float] = Field(default_factory=dict)
    scorecard_version: str | None = None
    input_hash: str | None = None
    features: dict[str, int | float] = Field(default_factory=dict)   # exactly what was sent (no PII)
    error: ScorecardError | None = None


# --------------------------------------------------------------------------- #
# 5. Credit memo
# --------------------------------------------------------------------------- #
class Fact(BaseModel):
    fact_id: str
    name: str
    value: str
    source: str  # agent/tool that produced it
    evidence: list[str] = Field(default_factory=list)


class MemoItem(BaseModel):
    text: str
    fact_ids: list[str]


class MemoDeviation(BaseModel):
    rule_id: str
    clause_id: str | None
    quoted_text: str | None
    explanation: str
    mitigants: str | None = None
    fact_ids: list[str]


class MemoRecommendation(BaseModel):
    decision: Recommendation
    reasons: list[MemoItem]
    conditions: list[str] = Field(default_factory=list)


class CreditMemo(BaseModel):
    version: int = 1
    summary: MemoItem
    strengths: list[MemoItem]
    risks: list[MemoItem]
    policy_deviations: list[MemoDeviation]
    recommendation: MemoRecommendation
    score_status: Literal["SCORED", "UNAVAILABLE"]
    status: Literal["VERIFIED", "NEEDS_REVIEW"] = "NEEDS_REVIEW"
    grounding_errors: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# 6. Human gate / 7. Action
# --------------------------------------------------------------------------- #
class HumanDecisionType(str, Enum):
    APPROVE = "APPROVE"
    APPROVE_WITH_CONDITIONS = "APPROVE_WITH_CONDITIONS"
    REJECT = "REJECT"
    SEND_BACK = "SEND_BACK"
    RETRY_SCORE = "RETRY_SCORE"  # not a decision; re-runs the scorecard + memo


class HumanDecision(BaseModel):
    decision: HumanDecisionType
    approver_id: str
    approver_role: str
    approved_amount: float | None = None
    conditions: list[str] = Field(default_factory=list)
    justification: str = ""
    reason_codes: list[str] = Field(default_factory=list)       # rule ids chosen as rejection reasons
    reason_clause_ids: list[str] = Field(default_factory=list)  # their policy clauses (required for REJECT)
    is_override: bool = False
    decided_at: datetime
    approval_token: str | None = None        # issued by the human gate after validation; the LOS requires it


class LosWriteResult(BaseModel):
    status: Literal["WRITTEN", "ALREADY_WRITTEN", "FAILED"]
    idempotency_key: str
    los_record_id: str | None = None
    verified: bool = False
    error: str | None = None


# --------------------------------------------------------------------------- #
# Audit
# --------------------------------------------------------------------------- #
class AuditEvent(BaseModel):
    ts: datetime
    application_ref: str
    actor: str  # agent / tool / user id
    step: str
    model: str | None = None
    prompt_version: str | None = None
    input_hash: str | None = None
    output_hash: str | None = None
    tool: str | None = None
    status: str = "ok"
    latency_ms: int | None = None
    tokens: int | None = None
    detail: str = ""
    trace_id: str | None = None   # links this audit line to its span in var/traces.jsonl


# --------------------------------------------------------------------------- #
# Guardrails
# --------------------------------------------------------------------------- #
class GuardrailResult(BaseModel):
    name: str  # pii | injection | fairness | grounding | clause_mapping | limits | no_decision_to_customer
    stage: str  # which node ran it
    passed: bool
    action: Literal["none", "masked", "flagged", "blocked", "regenerated", "stripped"] = "none"
    detail: str = ""
