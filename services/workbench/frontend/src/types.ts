export type PillKind = 'ai' | 'ok' | 'warn' | 'bad' | 'mute'

export interface QueueRow {
  app_id: string
  business_name: string
  requested_amount: number
  stage: string
  stage_label: string
  sla_due_at: string
  doc_completeness_pct: number
  risk_band: string | null
  deviations: number
  docs_with_gaps: number
  flags: string
  decision_outcome: string | null
  copilot_status: CopilotStatus
  copilot_note: string | null
}

export type CopilotStatus =
  | 'not_started' | 'running' | 'awaiting_applicant' | 'awaiting_underwriter' | 'awaiting_ops' | 'done' | 'needs_human'

export interface DecidedRow {
  app_id: string
  business_name: string
  requested_amount: number
  outcome: string
  outcome_label: string
  decided_at: string
  los_status: string
}

export interface Queue {
  open: QueueRow[]
  decided: DecidedRow[]
  running: number
  not_started: number
}

export interface Application {
  app_id: string
  business_name: string
  product: string
  tenor_months: number
  requested_amount: number
  stage: string
  stage_label: string
  state: 'ready' | 'missing' | 'working' | 'decided'
  submitted_at: string
  sla_due_at: string
}

export interface Step {
  step: string
  position: number
  status: 'waiting' | 'current' | 'done' | 'failed' | 'attention'
  note: string | null
}

export interface BannerData {
  kind: 'info' | 'warn' | 'bad'
  lead: string
  text: string
}

export interface DocRow {
  doc_type: string
  display_name: string | null
  status: 'received' | 'partly_readable' | 'partial' | 'missing'
  received_count: number
  required_count: number
  finding_note: string | null
  attention: boolean
}

export interface Finding {
  finding_id: string
  kind: 'missing_doc' | 'mismatch' | 'policy_check'
  check_name: string
  result: 'pass' | 'deviation' | 'pass_with_note' | 'info'
  severity: string
  computed_value: number | null
  threshold: number | null
  unit: string | null
  clause_no: string | null
  policy_version: string | null
  policy_text: string | null
  detail: string | null
}

export interface Chunk {
  rank: number
  score: number | null
  used: boolean
  chroma_chunk_id: string
  clause_no: string
  policy_version: string
  section_path: string | null
  page_no: number | null
  chunk_text: string
}

export interface RiskReason {
  code?: string
  text: string
  points?: number
}

export interface Risk {
  score: number | null
  band: string | null
  scorecard_version: string
  reason_codes: RiskReason[]
  status: 'ok' | 'pending' | 'error'
  called_at: string
}

export interface CitedFact {
  fact_id: string
  name: string | null      // null if the fact was not recorded for this memo
  value: string | null
  source: string | null
}

export interface Claim {
  text: string
  policy: { clause_no: string; policy_version: string; label: string } | null
  evidence: string | null
  facts: CitedFact[]
}

export interface MemoSection {
  key: string
  title: string
  claims: Claim[]
}

export interface Memo {
  memo_id: string
  status: string
  prompt_version: string
  model_name: string
  generation_seconds: number | null
  ai_disclosure: boolean
  sections: MemoSection[]
  revision: { edited_by: string; edited_text: string; edited_at: string } | null
}

export interface Fairness {
  protected_attrs_in_input: number
  proxy_fields_excluded: number
  reasons_mapped: number
  reasons_total: number
  lint_passed: number
  regenerations: number
}

export interface RequestDraft {
  request_id: string
  subject: string
  body: string
  missing_items: string[]
  status: 'draft' | 'edited' | 'handed_to_rm' | 'sent'
  handed_to: string | null
  handed_at: string | null
}

export interface ReasonCode {
  code: string
  label: string
  clause_no: string
  policy_version: string
  applies?: boolean
}

export interface Copilot {
  status: CopilotStatus
  note: string | null
  round: number
  current_node: string | null
  can_upload: boolean
  demo_upload_available: boolean
  can_retry_score: boolean
  blocked_reason: string | null
}

export interface FileRow {
  doc_id: string
  filename: string
  round: number
  doc_type: string
  method: string
  confidence: number | null
  pages: number
  pii_masked: Record<string, number>
  injection: boolean
  needs_review: boolean
}

export interface MaskedDoc {
  filename: string
  text: string
  tables: string[][][]
  injection_matches: string[]
}

export interface UploadResult {
  status: string
  accepted: string[]
  rejected: string[]
}

export interface TraceTable {
  title: string
  columns: string[]
  rows: (string | number | boolean | null)[][]
}

export interface TraceStage {
  index: number
  node: string
  label: string
  round: number | null
  latency_ms: number | null
  pending: boolean
  status: string
  summary: { label: string; value: string }[]
  tables: TraceTable[]
  text: { title: string; body: string }[]
  guardrails: { name: string; passed: boolean; action: string; detail: string }[]
  tools: { step: string; model: string | null; prompt: string | null; tool: string | null; tokens: number | null; status: string }[]
  raw: unknown
}

export interface DecisionRecord {
  outcome: 'approved' | 'rejected' | 'sent_back'
  outcome_label: string
  rationale: string
  conditions: string | null
  approved_amount: number | null
  decided_by: string
  decided_at: string
  reasons: ReasonCode[]
  approval_token_hint: string
  los_status: 'pending' | 'sent' | 'failed'
  los_error: string | null
  los_pushed_at: string | null
}

export interface Routing {
  route: 'STANDARD' | 'LOW_CONFIDENCE'
  score: number
  reasons: string[]
}

export interface CaseBundle {
  application: Application
  routing: Routing | null
  steps: Step[]
  banner: BannerData | null
  documents: DocRow[]
  findings: Finding[]
  chunks: Chunk[]
  risk: Risk | null
  memo: Memo | null
  fairness: Fairness | null
  request: RequestDraft | null
  decision: DecisionRecord | null
  decision_open: boolean
  decision_block_reason: string | null
  reason_codes: ReasonCode[]
  copilot: Copilot
  files: FileRow[]
}

export interface AuditEvent {
  event_id: number
  event_at: string
  actor_type: string
  actor_name: string
  action: string
  versions: string
  pii_tokens_masked: number | null
  injection_scan: string | null
}

export interface Alert {
  service: string
  status: string
  p95_ms: number | null
  message: string | null
  at: string
}

export interface Quality {
  median_memo_seconds: number | null
  p95_memo_seconds: number | null
  applications_today: number
  sent_back_for_documents: number
  guardrail_blocks_today: number
  pii_found_in_logs: number
  avg_cost_inr: number | null
  completeness_accuracy_pct: number | null
  citation_accuracy_pct: number | null
  alerts: Alert[]
}

export interface Me {
  user_id: string
  name: string
  role: 'underwriter' | 'analyst' | 'compliance' | string
  can_decide: boolean
  can_view_originals: boolean
}

export interface LoginResult {
  token: string
  user: Me
}

export interface DecisionInput {
  outcome: 'approved' | 'rejected' | 'sent_back'
  rationale: string
  conditions?: string
  approved_amount?: number
  reason_codes?: string[]
}
