import { api } from '../api'
import { inr, minutesSeconds, whenShort } from '../format'
import { Banner, useLoad } from '../ui'

const pct = (v: number | null) => (v == null ? 'pending eval' : `${v}%`)

export default function QualityPage() {
  const { data: q, error } = useLoad(api.quality, [])
  if (error) return <div className="card err">Could not load the dashboard: {error}</div>
  if (!q) return <p className="muted">Loading…</p>
  return (
    <>
      <div className="grid2">
        <div className="card">
          <h2>Turnaround</h2>
          <p className="muted" style={{ margin: '0 0 10px' }}>Submission to underwriter-ready memo (target under 5 min of compute)</p>
          <div className="kv">
            <span>Median memo time</span><b>{minutesSeconds(q.median_memo_seconds)}</b>
            <span>95th percentile</span><b>{minutesSeconds(q.p95_memo_seconds)}</b>
            <span>Applications today</span><b>{q.applications_today}</b>
            <span>Sent back for missing documents</span><b>{q.sent_back_for_documents}</b>
          </div>
        </div>
        <div className="card">
          <h2>Quality</h2>
          <p className="muted" style={{ margin: '0 0 10px' }}>Latest evaluation runs, plus today's guardrail activity</p>
          <div className="kv">
            <span>Document-completeness accuracy (target 90%)</span><b>{pct(q.completeness_accuracy_pct)}</b>
            <span>Policy answers cite correct clause (target 85%)</span><b>{pct(q.citation_accuracy_pct)}</b>
            <span>Guardrail blocks today</span><b>{q.guardrail_blocks_today}</b>
            <span>PII found in logs</span><b>{q.pii_found_in_logs}</b>
          </div>
        </div>
        <div className="card">
          <h2>Cost per application</h2>
          <div className="score">{inr(q.avg_cost_inr)}</div>
          <p className="muted">Model + OCR + compute, from recorded costs</p>
        </div>
        <div className="card">
          <h2>Active alerts</h2>
          {q.alerts.length === 0 && <p className="muted">No active alerts.</p>}
          {q.alerts.map((a) => (
            <Banner key={a.service} kind="warn">
              {a.message ?? `${a.service} is ${a.status}`} <span className="muted">({whenShort(a.at)})</span>
            </Banner>
          ))}
        </div>
      </div>
      <p className="muted" style={{ marginTop: 12 }}>
        Figures come from copilot.db. Accuracy shows "pending eval" until the evaluation runs are loaded.
      </p>
    </>
  )
}
