import { useEffect, useRef, useState, type ReactNode } from 'react'
import { api } from '../api'
import type { CaseBundle, FileRow, MaskedDoc } from '../types'
import { Banner, Modal, notify, Pill, useMe } from '../ui'

const norm = (s: string) => s.replace(/\s+/g, ' ').trim()

/** Clause text with the quoted policy sentence wrapped in <mark>. */
export function Highlighted({ text, quote }: { text: string; quote: string | null | undefined }): ReactNode {
  const t = norm(text)
  const q = quote ? norm(quote) : ''
  const i = q ? t.toLowerCase().indexOf(q.toLowerCase()) : -1
  if (i < 0) {
    return (
      <>
        <p className="prewrap">{text}</p>
        {q && <p className="prewrap"><b>Quoted:</b> <mark>{q}</mark></p>}
      </>
    )
  }
  return <p className="prewrap">{t.slice(0, i)}<mark>{t.slice(i, i + q.length)}</mark>{t.slice(i + q.length)}</p>
}

// ---------------------------------------------------------------- status strip
export function StatusStrip({ b, reload }: { b: CaseBundle; reload: () => void }) {
  const me = useMe()
  const c = b.copilot
  const id = b.application.app_id
  const [busy, setBusy] = useState(false)
  const [files, setFiles] = useState<File[]>([])
  const input = useRef<HTMLInputElement>(null)
  if (!c) return null

  async function act(fn: () => Promise<unknown>, ok: string) {
    setBusy(true)
    try {
      const r = await fn()
      const rej = (r as { rejected?: string[] })?.rejected
      notify(rej && rej.length ? `${ok} Rejected: ${rej.join('; ')}` : ok, rej && rej.length ? 'bad' : 'ok')
      setFiles([])
      if (input.current) input.current.value = ''
      reload()
    } catch (e) {
      notify((e as Error).message, 'bad')
    } finally {
      setBusy(false)
    }
  }

  const canRun = me && me.role !== 'compliance'
  return (
    <div className="strip">
      {c.status === 'not_started' && (
        <>
          <span className="muted">{c.note ?? 'The copilot has not processed this application yet.'}</span>
          {canRun && <button className="btn approve inline" disabled={busy} onClick={() => act(() => api.run(id), 'Copilot started.')}>Run copilot</button>}
        </>
      )}
      {c.status === 'running' && (
        <span><span className="spin" /> Running{c.current_node ? `: ${c.current_node}` : ''}… {c.note && <span className="muted">{c.note}</span>}</span>
      )}
      {c.status !== 'not_started' && c.status !== 'running' && c.note && <span className="muted">{c.note}</span>}
      {c.can_upload && canRun && (
        <div className="upload">
          <b>Applicant documents for round {c.round + 1}</b>
          <input ref={input} type="file" multiple accept=".pdf,.docx,.xlsx,.png,.jpg,.jpeg"
            onChange={(e) => setFiles(Array.from(e.target.files ?? []))} aria-label="Applicant documents" />
          <button className="btn approve inline" disabled={busy || files.length === 0}
            onClick={() => act(() => api.upload(id, files), `Documents submitted for round ${c.round + 1}.`)}>
            Submit documents for round {c.round + 1}
          </button>
          {c.demo_upload_available && (
            <button className="btn inline" disabled={busy}
              onClick={() => act(() => api.uploadDemo(id), 'Prepared demo re-upload submitted.')}>Use the prepared demo re-upload</button>
          )}
        </div>
      )}
      {c.can_retry_score && me?.can_decide && (
        <button className="btn inline" disabled={busy} onClick={() => act(() => api.retryScore(id), 'Risk score requested again.')}>Retry risk score</button>
      )}
      {(c.status === 'needs_human' || c.blocked_reason) && (
        <Banner kind="bad" lead={c.status === 'needs_human' ? 'Needs a person:' : 'Blocked:'}>{c.blocked_reason ?? c.note}</Banner>
      )}
    </div>
  )
}

// ---------------------------------------------------------------- uploaded documents
function OriginalModal({ appId, f, onClose }: { appId: string; f: FileRow; onClose: () => void }) {
  const [url, setUrl] = useState<string | null>(null)
  const [type, setType] = useState('')
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => {
    let u: string | null = null
    api.original(appId, f.doc_id)
      .then((blob) => {
        u = URL.createObjectURL(blob)
        setType(blob.type)
        setUrl(u)
      })
      .catch((e: Error) => setErr(e.message))
    return () => {
      if (u) URL.revokeObjectURL(u)
    }
  }, [appId, f.doc_id])
  const isPdf = type.includes('pdf') || f.filename.toLowerCase().endsWith('.pdf')
  const isImg = type.startsWith('image/')
  return (
    <Modal title={`Original: ${f.filename}`} onClose={onClose}>
      <p className="muted" style={{ marginTop: 0, fontSize: 12 }}>Contains personal data. Your view is recorded in the audit trail.</p>
      {err && <p className="err">{err}</p>}
      {!url && !err && <p className="muted">Loading…</p>}
      {url && isPdf && <iframe className="docframe" src={url} title={f.filename} />}
      {url && isImg && <img src={url} alt={f.filename} style={{ maxWidth: '100%' }} />}
      {url && !isPdf && !isImg && <a className="btn inline" href={url} download={f.filename}>Download {f.filename}</a>}
    </Modal>
  )
}

function MaskedModal({ appId, f, onClose }: { appId: string; f: FileRow; onClose: () => void }) {
  const [d, setD] = useState<MaskedDoc | null>(null)
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => {
    api.masked(appId, f.doc_id).then(setD).catch((e: Error) => setErr(e.message))
  }, [appId, f.doc_id])
  return (
    <Modal title={`What the agents saw: ${f.filename}`} onClose={onClose}>
      <p className="muted" style={{ marginTop: 0, fontSize: 12 }}>Only this masked text is stored and passed to the agents and any model.</p>
      {err && <p className="err">{err}</p>}
      {d && d.injection_matches.length > 0 && (
        <Banner kind="bad" lead="Suspected prompt injection, removed from all model input:">{d.injection_matches.join('; ')}</Banner>
      )}
      {d && <pre className="rawjson">{d.text || '(no text extracted)'}</pre>}
    </Modal>
  )
}

export function FilesTable({ b }: { b: CaseBundle }) {
  const me = useMe()
  const [orig, setOrig] = useState<FileRow | null>(null)
  const [masked, setMasked] = useState<FileRow | null>(null)
  const files = b.files ?? []
  if (files.length === 0) return null
  const id = b.application.app_id
  return (
    <>
      <h3 style={{ marginTop: 20 }}>Uploaded documents ({files.length})</h3>
      <table>
        <thead>
          <tr><th>Round</th><th>File</th><th>Classified as</th><th>Method</th><th>Conf.</th><th>Pages</th><th>PII masked</th><th>Flags</th><th /></tr>
        </thead>
        <tbody>
          {files.map((f) => (
            <tr key={f.doc_id}>
              <td>{f.round}</td>
              <td className="fname">{f.filename}</td>
              <td>{f.doc_type}</td>
              <td>{f.method}</td>
              <td>{f.confidence != null ? f.confidence.toFixed(2) : '-'}</td>
              <td>{f.pages}</td>
              <td className="muted">{Object.entries(f.pii_masked ?? {}).map(([k, n]) => `${k} ${n}`).join(', ') || 'none'}</td>
              <td>
                {f.injection && <Pill kind="bad">injection</Pill>}{' '}
                {f.needs_review && <Pill kind="warn">needs review</Pill>}
              </td>
              <td className="nowrap">
                {me?.can_view_originals && <button className="cite" onClick={() => setOrig(f)}>Original</button>}
                <button className="cite" onClick={() => setMasked(f)}>Masked text</button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {orig && <OriginalModal appId={id} f={orig} onClose={() => setOrig(null)} />}
      {masked && <MaskedModal appId={id} f={masked} onClose={() => setMasked(null)} />}
    </>
  )
}
