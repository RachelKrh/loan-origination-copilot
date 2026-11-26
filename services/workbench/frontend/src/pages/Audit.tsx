import { api } from '../api'
import { whenFull } from '../format'
import { go, useLoad } from '../ui'

export default function AuditPage({ appId }: { appId?: string }) {
  const queue = useLoad(api.queue, [])
  const ids = queue.data ? [...queue.data.open.map((r) => r.app_id), ...queue.data.decided.map((r) => r.app_id)] : []
  const id = appId ?? ids[0]
  const events = useLoad(() => (id ? api.audit(id) : Promise.resolve([])), [id])

  return (
    <div className="card">
      <h2>
        Audit trail <span className="muted" style={{ fontSize: 14 }}>· application </span>
        <select value={id ?? ''} onChange={(e) => go(`/audit/${e.target.value}`)} aria-label="Application">
          {ids.map((i) => <option key={i} value={i}>{i}</option>)}
        </select>
      </h2>
      <p className="muted" style={{ margin: '0 0 14px' }}>
        Every agent step, tool call and human action. Inputs are stored with PII tokenised. Read-only.
      </p>
      {events.error && <p className="err">Could not load the audit trail: {events.error}</p>}
      <div className="tl">
        {(events.data ?? []).map((e) => (
          <div key={e.event_id} className={`ev ${e.actor_type === 'human' ? 'human' : e.actor_type === 'guardrail' ? 'guardrail' : ''}`}>
            <b>{e.actor_name}</b> <span className="muted">{whenFull(e.event_at)}</span>
            <div>{e.action}</div>
            {e.versions && <div className="mono">{e.versions}</div>}
          </div>
        ))}
        {events.data && events.data.length === 0 && <p className="muted">No events recorded yet.</p>}
      </div>
    </div>
  )
}
