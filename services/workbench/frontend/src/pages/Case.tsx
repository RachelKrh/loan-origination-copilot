import { useState } from 'react'
import { api } from '../api'
import { baseClause, inr, minutesSeconds, whenShort } from '../format'
import { ApiError } from '../api'
import type { CaseBundle, Chunk, CitedFact, DecisionInput, DocRow, Finding, PillKind, ReasonCode } from '../types'
import { Banner, go, Modal, notify, Pill, useLoad, useMe } from '../ui'
import { FilesTable, Highlighted, StatusStrip } from './CaseExtras'
import TraceTab from './Trace'

const STEP_LABELS: Record<string, string> = {
  intake: 'Intake', documents: 'Documents', policy: 'Policy', risk: 'Risk', memo: 'Memo', decision: 'Your decision',
}
const TABS: [string, string][] = [
  ['memo', 'Credit memo draft'], ['trace', 'Agent trace'], ['docs', 'Documents'], ['policy', 'Policy findings'], ['risk', 'Risk score'],
]
const STEP_CLASS: Record<string, string> = { done: 'done', current: 'cur', waiting: 'wait', failed: 'fail', attention: 'attn' }

type OpenClause = (clauseNo: string, version: string) => void

function PolicyChip({ clauseNo, version, onOpen }: { clauseNo: string; version: string; onOpen: OpenClause }) {
  return (
    <button className="cite" onClick={() => onOpen(clauseNo, version)} title="Show the clause wording">
      Policy §{clauseNo} {version}
    </button>
  )
}

// Click the evidence tag to see what each F-number in it stands for: name, value and source.
function EvidenceChip({ label, facts }: { label: string; facts: CitedFact[] }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <button className="cite doc fact-chip" aria-expanded={open} title="Show the facts behind this sentence"
              onClick={() => setOpen((o) => !o)}>
        {label}
      </button>
      {open && (
        <span className="fact-panel" role="region" aria-label="Facts behind this sentence">
          {facts.length === 0 && <span className="muted">No facts recorded for this sentence.</span>}
          {facts.map((f) => (
            <span key={f.fact_id} className="fact-row">
              <b>{f.fact_id}</b> {f.name ?? <i className="muted">not recorded for this memo</i>}
              {f.value !== null && <> = <b>{f.value}</b></>}
              {f.source && <span className="muted"> · source: {f.source}</span>}
            </span>
          ))}
        </span>
      )}
    </>
  )
}

// ---------------------------------------------------------------- memo tab
function RequestDraftCard({ b, reload }: { b: CaseBundle; reload: () => void }) {
  const r = b.request!
  const id = b.application.app_id
  const [editing, setEditing] = useState(false)
  const [subject, setSubject] = useState(r.subject)
  const [body, setBody] = useState(r.body)
  const [busy, setBusy] = useState(false)
  const handed = r.status === 'handed_to_rm' || r.status === 'sent'

  async function run(fn: () => Promise<unknown>, ok: string) {
    setBusy(true)
    try {
      await fn()
      notify(ok)
      setEditing(false)
      reload()
    } catch (e) {
      notify((e as Error).message, 'bad')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <h3>Draft request to applicant</h3>
      <div className="draft">
        {editing ? (
          <>
            <label className="field" htmlFor="rq-subject">Subject</label>
            <input id="rq-subject" type="text" value={subject} onChange={(e) => setSubject(e.target.value)} />
            <label className="field" htmlFor="rq-body">Message</label>
            <textarea id="rq-body" style={{ minHeight: 220 }} value={body} onChange={(e) => setBody(e.target.value)} />
          </>
        ) : (
          <>
            <p style={{ marginTop: 0 }}><b>Subject:</b> {r.subject}</p>
            <pre>{r.body}</pre>
          </>
        )}
      </div>
      <div style={{ display: 'flex', gap: 8, marginTop: 10, alignItems: 'center', flexWrap: 'wrap' }}>
        {handed ? (
          <Pill kind="ok">Handed to the relationship manager {r.handed_at ? `on ${whenShort(r.handed_at)}` : ''}</Pill>
        ) : editing ? (
          <>
            <button className="btn approve inline" disabled={busy}
              onClick={() => run(() => api.editRequest(id, { subject, body }), 'Draft saved. Logged in the audit trail.')}>Save draft</button>
            <button className="btn inline" disabled={busy} onClick={() => { setEditing(false); setSubject(r.subject); setBody(r.body) }}>Cancel</button>
          </>
        ) : (
          <>
            <button className="btn inline" onClick={() => setEditing(true)}>Edit draft</button>
            <button className="btn approve inline" disabled={busy}
              onClick={() => run(() => api.handOff(id), 'Request handed to the relationship manager for sending. Logged in the audit trail.')}>
              Hand to relationship manager
            </button>
          </>
        )}
      </div>
    </>
  )
}

function MemoTab({ b, reload, onOpen }: { b: CaseBundle; reload: () => void; onOpen: OpenClause }) {
  const memo = b.memo
  const id = b.application.app_id
  const [editing, setEditing] = useState(false)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)

  if (!memo) {
    return (
      <>
        <Banner kind="info">No memo yet. The copilot starts drafting automatically once the document check passes.</Banner>
        {b.request && <RequestDraftCard b={b} reload={reload} />}
      </>
    )
  }

  const plain = memo.revision?.edited_text ?? memo.sections.map((s) => `${s.title}\n${s.claims.map((c) => `- ${c.text}`).join('\n')}`).join('\n\n')
  async function save() {
    setBusy(true)
    try {
      await api.editMemo(id, text)
      notify('Your edit is saved with your identity and timestamp. The AI draft is kept as it was.')
      setEditing(false)
      reload()
    } catch (e) {
      notify((e as Error).message, 'bad')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <Banner kind="info">
        <Pill kind="ai">AI draft</Pill> Drafted from verified facts only. {memo.prompt_version} · {memo.model_name} · drafted in{' '}
        {minutesSeconds(memo.generation_seconds)}. Edit anything before you decide.
      </Banner>
      {memo.revision && !editing && (
        <div className="draft" style={{ marginBottom: 12 }}>
          <b>Your edited version</b> <span className="muted">saved {whenShort(memo.revision.edited_at)} by {memo.revision.edited_by}</span>
          <pre style={{ marginTop: 6 }}>{memo.revision.edited_text}</pre>
        </div>
      )}
      {editing ? (
        <div style={{ marginBottom: 12 }}>
          <textarea style={{ minHeight: 260 }} value={text} onChange={(e) => setText(e.target.value)} aria-label="Edit memo text" />
          <div style={{ display: 'flex', gap: 8, marginTop: 8 }}>
            <button className="btn approve inline" disabled={busy || !text.trim()} onClick={save}>Save my version</button>
            <button className="btn inline" disabled={busy} onClick={() => setEditing(false)}>Cancel</button>
          </div>
        </div>
      ) : (
        !b.decision && <button className="btn inline" style={{ marginBottom: 8 }} onClick={() => { setText(plain); setEditing(true) }}>Edit memo</button>
      )}
      <div className="memo">
        {memo.sections.map((s) => {
          const inline = s.key === 'summary' || s.key === 'recommendation' || (s.key === 'deviations')
          const claims = s.claims.map((c, i) => (
            <span key={i}>
              {c.text}
              {c.policy && <PolicyChip clauseNo={c.policy.clause_no} version={c.policy.policy_version} onOpen={onOpen} />}
              {c.evidence && <EvidenceChip label={c.evidence} facts={c.facts} />}{' '}
            </span>
          ))
          return (
            <div key={s.key}>
              <h3>{s.title}</h3>
              {inline ? (
                <p>{claims}</p>
              ) : (
                <ul>{claims.map((node, i) => <li key={i}>{node}</li>)}</ul>
              )}
              {s.key === 'recommendation' && (
                <p><i>This recommendation is a draft for the underwriter. It is not a decision.</i></p>
              )}
            </div>
          )
        })}
      </div>
    </>
  )
}

// ---------------------------------------------------------------- documents tab
const DOC_PILL: Record<DocRow['status'], PillKind> = { received: 'ok', partly_readable: 'bad', partial: 'bad', missing: 'bad' }

function DocsTab({ docs }: { docs: DocRow[] }) {
  const label = (d: DocRow) =>
    d.status === 'received' ? 'Received' : d.status === 'partly_readable' ? 'Partly readable' : d.status === 'partial' ? `${d.received_count} of ${d.required_count}` : 'Missing'
  return (
    <table>
      <thead><tr><th>Document</th><th>Status</th><th>What the copilot found</th></tr></thead>
      <tbody>
        {docs.map((d) => (
          <tr key={d.doc_type}>
            <td>{d.display_name ?? d.doc_type}</td>
            <td><Pill kind={d.status === 'received' && d.attention ? 'warn' : DOC_PILL[d.status]}>{label(d)}</Pill></td>
            <td>{d.finding_note}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

// ---------------------------------------------------------------- policy tab
const RESULT_LABEL: Record<Finding['result'], string> = { pass: 'Pass', deviation: 'Deviation', pass_with_note: 'Pass with note', info: 'Info' }

function FindingRow({ f, onOpen }: { f: Finding; onOpen: OpenClause }) {
  const dev = f.result !== 'pass'
  return (
    <tr className={dev ? (f.severity === 'high' ? 'dev high' : 'dev') : ''}>
      <td>{f.check_name}{dev && f.detail && <div className="muted" style={{ fontSize: 12 }}>{f.detail}</div>}</td>
      <td><Pill kind={f.result === 'pass' ? 'ok' : f.severity === 'high' ? 'bad' : 'warn'}>{RESULT_LABEL[f.result]}</Pill></td>
      <td>{f.clause_no && f.policy_version && <PolicyChip clauseNo={f.clause_no} version={f.policy_version} onOpen={onOpen} />}</td>
      <td className="muted">{f.policy_text ? <>“<mark>{f.policy_text}</mark>”</> : ''}</td>
    </tr>
  )
}

function PolicyTab({ b, onOpen }: { b: CaseBundle; onOpen: OpenClause }) {
  const [showPassed, setShowPassed] = useState(false)
  const devClauses = new Set(b.findings.filter((f) => f.result !== 'pass' && f.clause_no).map((f) => f.clause_no as string))
  const shownChunks = showPassed ? b.chunks : b.chunks.filter((c) => devClauses.has(c.clause_no))
  const checks = b.findings.filter((f) => f.kind !== 'missing_doc')
  if (checks.length === 0) return <p className="muted">Policy check starts after the documents are complete.</p>
  const devs = checks.filter((f) => f.result !== 'pass').sort((a, c) => (a.severity === 'high' ? 0 : 1) - (c.severity === 'high' ? 0 : 1))
  const passed = checks.filter((f) => f.result === 'pass')
  return (
    <>
      <Banner kind="info">
        Rules and numbers are computed by the rules engine. The language model only matches findings to clauses and writes the wording.
        Every finding carries its clause.
      </Banner>
      <table>
        <thead><tr><th>Check</th><th>Result</th><th>Clause</th><th>Policy text</th></tr></thead>
        <tbody>
          {devs.map((f) => <FindingRow key={f.finding_id} f={f} onOpen={onOpen} />)}
          {devs.length === 0 && <tr><td colSpan={4} className="muted">No deviations: every policy check passed.</td></tr>}
          {showPassed && passed.map((f) => <FindingRow key={f.finding_id} f={f} onOpen={onOpen} />)}
        </tbody>
      </table>
      {passed.length > 0 && (
        <button className="btn inline" style={{ marginTop: 8 }} onClick={() => setShowPassed((v) => !v)}>
          {showPassed ? 'Hide passed checks' : `Show passed checks (${passed.length})`}
        </button>
      )}
      {shownChunks.length > 0 && (
        <>
          <h3 style={{ marginTop: 20 }}>
            {showPassed ? `Clauses the copilot retrieved (${b.chunks.length})` : `Clauses behind the deviations (${shownChunks.length} of ${b.chunks.length} retrieved)`}
          </h3>
          <p className="muted" style={{ margin: '0 0 4px', fontSize: 12 }}>
            Saved copies of the policy wording as it stood at the time of the check, best match first.
          </p>
          {shownChunks.map((c) => (
            <div key={c.chroma_chunk_id} className={`chunk ${c.used ? 'used' : ''}`}>
              <div className="head">
                <span className="muted">#{c.rank}</span>
                <b>§{c.clause_no}</b>
                <Pill kind={c.used ? 'ok' : 'mute'}>{c.used ? 'Cited in a finding' : 'Considered, not cited'}</Pill>
                <span className="muted">{c.section_path}{c.page_no ? ` · page ${c.page_no}` : ''}{c.score != null ? ` · score ${c.score.toFixed(2)}` : ''}</span>
              </div>
              <div className="text"><Highlighted text={c.chunk_text} quote={b.findings.find((f) => f.clause_no === c.clause_no && f.policy_text)?.policy_text} /></div>
              <div className="mono">{c.chroma_chunk_id}</div>
            </div>
          ))}
        </>
      )}
    </>
  )
}

// ---------------------------------------------------------------- risk tab
function RiskTab({ b }: { b: CaseBundle }) {
  const r = b.risk
  if (!r) return <p className="muted">Risk score is requested after the policy check.</p>
  if (r.status !== 'ok' || r.score == null) {
    return <Banner kind="warn">The scorecard has not returned a score yet ({r.status}). The case can continue; the score shows as pending.</Banner>
  }
  const left = Math.max(0, Math.min(100, (r.score - 300) / 6))
  return (
    <>
      <div style={{ display: 'flex', gap: 24, alignItems: 'center', flexWrap: 'wrap' }}>
        <div>
          <div className="score">{r.score}</div>
          <div className="muted">{r.band} risk band</div>
        </div>
        <div style={{ flex: 1, minWidth: 240 }}>
          <div className="gauge"><i style={{ left: `${left}%` }} /></div>
          <div style={{ display: 'flex', justifyContent: 'space-between' }} className="muted"><span>300</span><span>900</span></div>
        </div>
      </div>
      <Banner kind="info"><Pill kind="mute">{r.scorecard_version}</Pill> Score comes from the bank's existing scorecard. The copilot cannot create or change it.</Banner>
      <h3>Top reason codes</h3>
      {r.reason_codes.length === 0 ? <p className="muted">No factors lowered the score.</p> : (
        <ol>{r.reason_codes.map((x, i) => <li key={i}>{x.text}{x.points != null && <span className="muted"> ({x.points} points)</span>}</li>)}</ol>
      )}
    </>
  )
}

// ---------------------------------------------------------------- decision
function DecisionResult({ b, reload }: { b: CaseBundle; reload: () => void }) {
  const d = b.decision!
  const [busy, setBusy] = useState(false)
  async function retry() {
    setBusy(true)
    try {
      const r = await api.retryLos(b.application.app_id)
      notify(r.los_status === 'sent' ? 'The decision is now recorded in the LOS.' : `The LOS update failed again: ${r.los_error}`, r.los_status === 'sent' ? 'ok' : 'bad')
      reload()
    } catch (e) {
      notify((e as Error).message, 'bad')
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="card">
      <h3>Decision recorded</h3>
      <p style={{ margin: '0 0 8px' }}><Pill kind={d.outcome === 'approved' ? 'ok' : d.outcome === 'rejected' ? 'bad' : 'warn'}>{d.outcome_label}</Pill></p>
      <div className="kv">
        <span>Decided by</span><b>{d.decided_by}</b>
        <span>When</span><b>{whenShort(d.decided_at)}</b>
        {d.approved_amount != null && <><span>Approved amount</span><b>{inr(d.approved_amount)}</b></>}
        <span>Approval token</span><b className="mono">{d.approval_token_hint}</b>
      </div>
      <p className="muted" style={{ marginBottom: 2 }}>Rationale</p>
      <p className="prewrap" style={{ marginTop: 0 }}>{d.rationale}</p>
      {d.conditions && <><p className="muted" style={{ marginBottom: 2 }}>Conditions</p><p className="prewrap" style={{ marginTop: 0 }}>{d.conditions}</p></>}
      {d.reasons.length > 0 && (
        <>
          <p className="muted" style={{ marginBottom: 2 }}>Rejection reasons</p>
          <ul style={{ marginTop: 0 }}>{d.reasons.map((r) => <li key={r.code}>{r.label} <span className="cite doc">§{r.clause_no}</span></li>)}</ul>
        </>
      )}
      <hr style={{ border: 0, borderTop: '1px solid var(--line)' }} />
      <p style={{ margin: '8px 0 4px' }}>
        <b>Loan Origination System: </b>
        {d.los_status === 'sent' ? <Pill kind="ok">Recorded</Pill> : d.los_status === 'failed' ? <Pill kind="bad">Not yet recorded</Pill> : <Pill kind="warn">Pending</Pill>}
      </p>
      {d.los_status === 'failed' && (
        <>
          <p className="err" style={{ margin: '4px 0' }}>{d.los_error}</p>
          <button className="btn inline" disabled={busy} onClick={retry}>Retry LOS update</button>
        </>
      )}
      <p className="muted" style={{ fontSize: 12, marginBottom: 0 }}>
        Communication to the applicant goes through the bank's normal channel, not this system.
      </p>
    </div>
  )
}

function ReasonList({ items, picked, setPicked }: { items: ReasonCode[]; picked: string[]; setPicked: (f: (p: string[]) => string[]) => void }) {
  return (
    <div className="chips">
      {items.map((r) => (
        <label key={r.code} className={r.applies ? '' : 'na'}>
          <input type="checkbox" checked={picked.includes(r.code)}
            onChange={(e) => setPicked((p) => (e.target.checked ? [...p, r.code] : p.filter((x) => x !== r.code)))} />
          <span>{r.label} <span className="cite doc">§{r.clause_no}</span></span>
        </label>
      ))}
    </div>
  )
}

function DecisionCard({ b, reload }: { b: CaseBundle; reload: () => void }) {
  const me = useMe()
  const id = b.application.app_id
  const [blocked, setBlocked] = useState<string | null>(null)
  const [rationale, setRationale] = useState('')
  const [amount, setAmount] = useState('')
  const [conditions, setConditions] = useState('')
  const [rejectOpen, setRejectOpen] = useState(false)
  const [picked, setPicked] = useState<string[]>([])
  const [busy, setBusy] = useState(false)

  if (b.decision) return <DecisionResult b={b} reload={reload} />
  if (me && !me.can_decide) {
    return (
      <div className="card">
        <h3>Your decision</h3>
        <Banner kind="info">Only an underwriter can decide. You are signed in as {me.role}.</Banner>
      </div>
    )
  }
  const enabled = b.decision_open && !busy
  const applies = b.reason_codes.filter((r) => r.applies)
  const others = b.reason_codes.filter((r) => !r.applies)

  async function submit(outcome: DecisionInput['outcome']) {
    if (!rationale.trim()) return notify('Please add your rationale first. It is recorded in the audit trail.', 'bad')
    if (outcome === 'rejected' && picked.length === 0) return notify('Choose at least one reason from the approved list.', 'bad')
    const body: DecisionInput = { outcome, rationale, conditions: conditions.trim() || undefined }
    if (outcome === 'rejected') body.reason_codes = picked
    if (outcome === 'approved' && amount.trim()) {
      const n = Number(amount.replace(/,/g, ''))
      if (!Number.isFinite(n) || n <= 0) return notify('Enter the approved amount as a number in rupees.', 'bad')
      body.approved_amount = Math.round(n)
    }
    setBusy(true)
    setBlocked(null)
    try {
      const d = await api.decide(id, body)
      notify(d.los_status === 'sent'
        ? `${d.outcome_label} by you. Logged with your identity and timestamp, and recorded in the LOS.`
        : `${d.outcome_label} by you and saved, but the LOS update failed: ${d.los_error}`, d.los_status === 'sent' ? 'ok' : 'bad')
      reload()
    } catch (e) {
      const msg = (e as Error).message
      if (e instanceof ApiError && (e.status === 422 || e.status === 403 || e.status === 409)) setBlocked(msg)
      notify(msg, 'bad')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="card">
      <h3>Your decision</h3>
      {b.routing?.route === 'LOW_CONFIDENCE' && (
        <Banner kind="warn" lead="Routed to you for low confidence.">
          Confidence {b.routing.score.toFixed(2)} is below the threshold. Reasons: {b.routing.reasons.join('; ')}. 
          Approving needs a written justification, like an override.
        </Banner>
      )}
      {blocked && <Banner kind="bad" lead="Blocked:">{blocked}</Banner>}
      <p className="muted" style={{ margin: '0 0 8px', fontSize: 13 }}>
        {b.decision_open
          ? 'Only you can approve, reject or send back. The system will not tell the applicant anything.'
          : b.decision_block_reason}
      </p>
      <textarea placeholder="Rationale (required)" aria-label="Rationale" value={rationale} disabled={!enabled} onChange={(e) => setRationale(e.target.value)} />
      <label className="field" htmlFor="amt">Approved amount in ₹ (optional, defaults to the requested {inr(b.application.requested_amount)})</label>
      <input id="amt" type="text" inputMode="numeric" value={amount} disabled={!enabled} onChange={(e) => setAmount(e.target.value)} />
      <label className="field" htmlFor="cond">Conditions (optional)</label>
      <textarea id="cond" style={{ minHeight: 44 }} value={conditions} disabled={!enabled} onChange={(e) => setConditions(e.target.value)} />
      <button className="btn approve" disabled={!enabled} onClick={() => submit('approved')}>Approve</button>
      <button className="btn" disabled={!enabled} onClick={() => submit('sent_back')}>Send back for more information</button>
      <button className="btn reject" disabled={!enabled} onClick={() => setRejectOpen((v) => !v)}>Reject...</button>
      {rejectOpen && enabled && (
        <div>
          <h3 style={{ marginTop: 14 }}>Rejection reasons</h3>
          <p className="muted" style={{ fontSize: 12, margin: 0 }}>Choose from the approved list. Each reason is tied to a written policy clause.</p>
          {applies.length > 0 && (
            <>
              <p className="field" style={{ marginBottom: 0 }}><b>Supported by this case's findings</b></p>
              <ReasonList items={applies} picked={picked} setPicked={setPicked} />
            </>
          )}
          {others.length > 0 && (
            <>
              <p className="field" style={{ marginBottom: 0 }}>Other approved reasons (the gate will block a reason this case does not support)</p>
              <ReasonList items={others} picked={picked} setPicked={setPicked} />
            </>
          )}
          <button className="btn reject" onClick={() => submit('rejected')}>Confirm rejection</button>
        </div>
      )}
    </div>
  )
}

function FairnessCard({ b }: { b: CaseBundle }) {
  const f = b.fairness
  return (
    <div className="card">
      <h3>Fair-lending check</h3>
      {f ? (
        <div className="kv">
          <span>Protected attributes in model input</span><b>{f.protected_attrs_in_input === 0 ? 'None' : f.protected_attrs_in_input}</b>
          <span>Proxy fields (PIN code, locality) excluded</span><b>{f.proxy_fields_excluded ? 'Yes' : 'No'}</b>
          <span>Reasons mapped to a policy clause</span><b>{f.reasons_mapped} of {f.reasons_total}</b>
          <span>Memo scan (automated lint)</span><b>{f.lint_passed ? 'Passed' : 'Failed'}{f.regenerations ? ` after ${f.regenerations} redraft${f.regenerations > 1 ? 's' : ''}` : ''}</b>
        </div>
      ) : (
        <p className="muted" style={{ margin: 0 }}>These checks run when the memo is drafted.</p>
      )}
      <p className="muted" style={{ fontSize: 12, margin: '8px 0 0' }}>
        Gender, religion and location proxies are removed before any model sees the case, and the memo is checked again after it is drafted.
      </p>
    </div>
  )
}

// ---------------------------------------------------------------- page
export default function CasePage({ id, tab }: { id: string; tab: string }) {
  const { data: b, error, reload } = useLoad(() => api.application(id), [id], (d) => (d?.copilot?.status === 'running' ? 1500 : null))
  const [clause, setClause] = useState<{ clauseNo: string; version: string } | null>(null)

  if (error) return <div className="card err">Could not load {id}: {error}</div>
  if (!b) return <p className="muted">Loading…</p>

  const a = b.application
  const active = TABS.some(([k]) => k === tab) ? tab : 'memo'
  const open: OpenClause = (clauseNo, version) => setClause({ clauseNo, version })
  const chunk: Chunk | undefined = clause
    ? b.chunks.find((c) => c.clause_no === baseClause(clause.clauseNo) && c.policy_version === clause.version)
      ?? b.chunks.find((c) => c.clause_no === baseClause(clause.clauseNo))
    : undefined
  const finding = clause ? b.findings.find((f) => f.clause_no && baseClause(f.clause_no) === baseClause(clause.clauseNo)) : undefined

  return (
    <>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 12, marginBottom: 12, flexWrap: 'wrap' }}>
        <h2>{a.business_name}</h2>
        <span className="muted">{a.app_id} · {inr(a.requested_amount)} · Working-capital loan, {a.tenor_months} months</span>
        <Pill kind={a.state === 'ready' || a.state === 'decided' ? 'ok' : a.state === 'missing' ? 'bad' : 'ai'}>{a.stage_label}</Pill>
      </div>
      <StatusStrip b={b} reload={reload} />
      <div className="layout">
        <div className="card">
          <h3>Copilot pipeline</h3>
          <ol className="stepper">
            {b.steps.map((s, i) => (
              <li key={s.step} className={STEP_CLASS[s.status]}>
                <span className="dot">{s.status === 'done' ? '✓' : i + 1}</span>
                <div><b>{STEP_LABELS[s.step] ?? s.step}</b><small>{s.note}</small></div>
              </li>
            ))}
          </ol>
        </div>

        <div className="card">
          {b.banner && <Banner kind={b.banner.kind} lead={b.banner.lead}>{b.banner.text}</Banner>}
          <div className="subtabs">
            {TABS.map(([k, label]) => (
              <button key={k} className={active === k ? 'on' : ''} onClick={() => go(`/case/${id}/${k}`)}>{label}</button>
            ))}
          </div>
          {active === 'memo' && <MemoTab b={b} reload={reload} onOpen={open} />}
          {active === 'docs' && <><DocsTab docs={b.documents} /><FilesTable b={b} /></>}
          {active === 'trace' && <TraceTab id={id} live={b.copilot?.status === 'running'} />}
          {active === 'policy' && <PolicyTab b={b} onOpen={open} />}
          {active === 'risk' && <RiskTab b={b} />}
        </div>

        <div>
          <DecisionCard b={b} reload={reload} />
          <FairnessCard b={b} />
        </div>
      </div>

      {clause && (
        <Modal title={`Policy §${clause.clauseNo} ${clause.version}`} onClose={() => setClause(null)}>
          {chunk ? (
            <>
              <p className="muted" style={{ margin: '0 0 8px' }}>{chunk.section_path}{chunk.page_no ? ` · page ${chunk.page_no}` : ''}</p>
              <Highlighted text={chunk.chunk_text} quote={finding?.policy_text} />
              <p className="mono">{chunk.chroma_chunk_id}</p>
            </>
          ) : finding?.policy_text ? (
            <p className="prewrap">“{finding.policy_text}”</p>
          ) : (
            <p className="muted">The wording of this clause was not saved with this case.</p>
          )}
          <p className="muted" style={{ fontSize: 12, marginBottom: 0 }}>A saved copy of the policy text as it stood when the copilot checked this case.</p>
        </Modal>
      )}
    </>
  )
}
