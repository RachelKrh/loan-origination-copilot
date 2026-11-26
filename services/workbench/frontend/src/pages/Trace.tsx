import { useState } from 'react'
import { api } from '../api'
import type { PillKind, TraceStage } from '../types'
import { Pill, useLoad } from '../ui'

const STATUS_PILL: Record<string, PillKind> = { ok: 'ok', blocked: 'bad', degraded: 'warn', error: 'bad', waiting: 'ai' }
const cell = (v: unknown) => (v === null || v === undefined ? '' : typeof v === 'boolean' ? (v ? 'yes' : 'no') : String(v))

function Stage({ s, open }: { s: TraceStage; open: boolean }) {
  const [raw, setRaw] = useState(false)
  const status = s.pending ? 'waiting' : s.status
  return (
    <details className="stage card" open={open}>
      <summary>
        <b>{s.index}. {s.label}</b>
        <span className="muted"> · round {s.round ?? 1}{s.latency_ms != null ? ` · ${s.latency_ms} ms` : ''}</span>{' '}
        <Pill kind={STATUS_PILL[status] ?? 'mute'}>{status}</Pill>
      </summary>
      <div className="stage-body">
        {s.pending && <p className="muted">Waiting for a person to act on this stage.</p>}
        {s.summary.length > 0 && (
          <div className="kv" style={{ marginBottom: 10 }}>
            {s.summary.map((x, i) => (
              <span key={i} style={{ display: 'contents' }}><span>{x.label}</span><b>{x.value}</b></span>
            ))}
          </div>
        )}
        {s.tables.map((t, i) => (
          <div key={i} className="ttable">
            <h4>{t.title}</h4>
            <table>
              <thead><tr>{t.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
              <tbody>{t.rows.map((r, j) => <tr key={j}>{r.map((v, k) => <td key={k}>{cell(v)}</td>)}</tr>)}</tbody>
            </table>
          </div>
        ))}
        {s.text.map((t, i) => (
          <div key={i} className="ttable">
            <h4>{t.title}</h4>
            <div className="draft"><pre>{t.body}</pre></div>
          </div>
        ))}
        {s.guardrails.length > 0 && (
          <div className="ttable">
            <h4>Guardrails run at this stage</h4>
            <table>
              <thead><tr><th>Guardrail</th><th>Passed</th><th>Action</th><th>Detail</th></tr></thead>
              <tbody>
                {s.guardrails.map((g, i) => (
                  <tr key={i}>
                    <td>{g.name}</td>
                    <td><Pill kind={g.passed ? 'ok' : 'bad'}>{g.passed ? 'yes' : 'no'}</Pill></td>
                    <td>{g.action}</td>
                    <td className="muted">{g.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {s.tools.length > 0 && (
          <div className="ttable">
            <h4>Model and tools used</h4>
            <table>
              <thead><tr><th>Step</th><th>Model</th><th>Prompt</th><th>Tool</th><th>Tokens</th><th>Status</th></tr></thead>
              <tbody>
                {s.tools.map((t, i) => (
                  <tr key={i}><td>{t.step}</td><td>{cell(t.model)}</td><td>{cell(t.prompt)}</td><td>{cell(t.tool)}</td><td>{cell(t.tokens)}</td><td>{t.status}</td></tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <button className="btn inline" onClick={() => setRaw((v) => !v)}>{raw ? 'Hide raw JSON' : 'Show raw JSON'}</button>
        {raw && <pre className="rawjson">{JSON.stringify(s.raw, null, 2)}</pre>}
      </div>
    </details>
  )
}

export default function TraceTab({ id, live }: { id: string; live: boolean }) {
  const { data, error } = useLoad(() => api.trace(id), [id], () => (live ? 1500 : null))
  if (error) return <p className="err">Could not load the agent trace: {error}</p>
  if (!data) return <p className="muted">Loading…</p>
  if (data.length === 0) return <p className="muted">No stages have run yet. Start the copilot to see each agent's output.</p>
  return (
    <>
      <p className="muted" style={{ margin: '0 0 8px', fontSize: 12 }}>
        Each panel shows exactly what that stage produced, read from the workflow checkpoint saved after it ran. Earlier rounds stay visible.
      </p>
      {data.map((s, i) => <Stage key={`${s.index}-${s.node}`} s={s} open={i === data.length - 1} />)}
    </>
  )
}
