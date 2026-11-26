import { useState } from 'react'
import { api } from '../api'
import { inr, slaLeft, whenShort } from '../format'
import type { CopilotStatus, PillKind, QueueRow } from '../types'
import { go, notify, Pill, useLoad, useMe } from '../ui'

function stageKind(r: QueueRow): PillKind {
  if (r.stage === 'documents_missing' || r.decision_outcome === 'sent_back') return 'bad'
  if (r.stage === 'awaiting_decision' || r.stage === 'memo_ready') return 'ok'
  return 'ai'
}

const COPILOT_PILL: Record<CopilotStatus, PillKind> = {
  not_started: 'mute', running: 'ai', awaiting_applicant: 'bad', awaiting_underwriter: 'ok', awaiting_ops: 'warn',
  done: 'ok', needs_human: 'bad',
}

export default function QueuePage() {
  const me = useMe()
  const { data, error, reload } = useLoad(api.queue, [], (d) => (d && d.running > 0 ? 1500 : null))
  const [busy, setBusy] = useState(false)
  if (error) return <div className="card err">Could not load the queue: {error}</div>
  if (!data) return <p className="muted">Loading…</p>

  async function runAll() {
    setBusy(true)
    try {
      const r = await api.runAll()
      notify(r.started ? `Copilot started on ${r.started} application(s).` : 'Nothing new to run.')
      reload()
    } catch (e) {
      notify((e as Error).message, 'bad')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <div className="card">
        <div className="toolbar">
          <div>
            <h2>Work queue</h2>
            <p className="muted" style={{ margin: 0 }}>
              Applications the copilot has prepared for you. Sorted by SLA clock (target: decision within 3 working days).
            </p>
          </div>
          <div className="sp" />
          {data.running > 0 && <Pill kind="ai"><span className="spin" /> {data.running} running</Pill>}
          {me && me.role !== 'compliance' && (
            <button className="btn approve inline" disabled={busy || data.not_started === 0} onClick={runAll}>
              Run copilot on all new applications ({data.not_started})
            </button>
          )}
        </div>
        <table>
          <thead>
            <tr>
              <th>Application</th><th>Business</th><th>Requested</th><th>Copilot</th><th>Stage</th>
              <th>Doc completeness</th><th>Risk band</th><th>SLA clock</th><th>Flags</th>
            </tr>
          </thead>
          <tbody>
            {data.open.map((r) => (
              <tr key={r.app_id} className="row" onClick={() => go(`/case/${r.app_id}`)}>
                <td><b>{r.app_id}</b></td>
                <td>{r.business_name}</td>
                <td>{inr(r.requested_amount)}</td>
                <td>
                  <Pill kind={COPILOT_PILL[r.copilot_status] ?? 'mute'}>
                    {r.copilot_status === 'running' && <span className="spin" />} {r.copilot_note ?? r.copilot_status}
                  </Pill>
                </td>
                <td><Pill kind={stageKind(r)}>{r.stage_label}</Pill></td>
                <td>
                  <span className="bar"><i style={{ width: `${r.doc_completeness_pct}%` }} /></span> {r.doc_completeness_pct}%
                </td>
                <td>{r.risk_band ?? '-'}</td>
                <td>{slaLeft(r.sla_due_at)}</td>
                <td>{r.flags}</td>
              </tr>
            ))}
            {data.open.length === 0 && (
              <tr><td colSpan={9} className="muted">Nothing waiting for you.</td></tr>
            )}
          </tbody>
        </table>
      </div>
      {data.decided.length > 0 && (
        <div className="card">
          <h3>Decided</h3>
          <table>
            <thead>
              <tr><th>Application</th><th>Business</th><th>Requested</th><th>Decision</th><th>Decided</th><th>LOS</th></tr>
            </thead>
            <tbody>
              {data.decided.map((r) => (
                <tr key={r.app_id} className="row" onClick={() => go(`/case/${r.app_id}`)}>
                  <td><b>{r.app_id}</b></td>
                  <td>{r.business_name}</td>
                  <td>{inr(r.requested_amount)}</td>
                  <td><Pill kind={r.outcome === 'approved' ? 'ok' : 'bad'}>{r.outcome_label}</Pill></td>
                  <td>{whenShort(r.decided_at)}</td>
                  <td>
                    {r.los_status === 'sent' ? <Pill kind="ok">Recorded</Pill> : <Pill kind="bad">Not yet in LOS</Pill>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="muted" style={{ marginTop: 12 }}>
        All data is synthetic (50 sample applications). Click a row to open it.
      </p>
    </>
  )
}
