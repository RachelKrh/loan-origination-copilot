import type {
  AuditEvent, CaseBundle, DecisionInput, DecisionRecord, LoginResult, MaskedDoc, Me, Quality, Queue, RequestDraft,
  TraceStage, UploadResult,
} from './types'

export const getToken = () => sessionStorage.getItem('token')
export const setToken = (t: string | null) => (t ? sessionStorage.setItem('token', t) : sessionStorage.removeItem('token'))

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function raw(path: string, init?: RequestInit): Promise<Response> {
  const token = getToken()
  const headers: Record<string, string> = { ...((init?.headers as Record<string, string>) ?? {}) }
  if (!(init?.body instanceof FormData) && init?.body !== undefined) headers['Content-Type'] = 'application/json'
  if (token) headers.Authorization = `Bearer ${token}`
  const r = await fetch(`/api${path}`, { ...init, headers })
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`
    try {
      const j = await r.json()
      const d = j.detail
      if (typeof d === 'string') msg = d
      else if (Array.isArray(d)) msg = d.map((x: { msg?: string; loc?: unknown[] }) => `${(x.loc ?? []).slice(1).join('.')} ${x.msg ?? ''}`.trim()).join('; ')
    } catch {
      /* keep the status text */
    }
    if (r.status === 401 && path !== '/login') {
      setToken(null)
      window.dispatchEvent(new Event('auth-required'))
    }
    throw new ApiError(r.status, msg)
  }
  return r
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  return (await (await raw(path, init)).json()) as T
}

const post = (body?: unknown): RequestInit => ({ method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) })

export const api = {
  login: (user_id: string, password: string) => call<LoginResult>('/login', post({ user_id, password })),
  logout: () => call<{ status: string }>('/logout', post()),
  me: () => call<Me>('/me'),
  queue: () => call<Queue>('/queue'),
  runAll: () => call<{ started: number }>('/run-all', post()),
  application: (id: string) => call<CaseBundle>(`/applications/${id}`),
  run: (id: string) => call<{ status: string }>(`/applications/${id}/run`, post()),
  trace: (id: string) => call<TraceStage[]>(`/applications/${id}/trace`),
  upload: (id: string, files: File[]) => {
    const fd = new FormData()
    files.forEach((f) => fd.append('files', f))
    return call<UploadResult>(`/applications/${id}/documents`, { method: 'POST', body: fd })
  },
  uploadDemo: (id: string) => call<UploadResult>(`/applications/${id}/documents/demo`, post()),
  original: async (id: string, docId: string) => (await raw(`/applications/${id}/files/${docId}/original`)).blob(),
  masked: (id: string, docId: string) => call<MaskedDoc>(`/applications/${id}/files/${docId}/masked`),
  retryScore: (id: string) => call<{ status: string }>(`/applications/${id}/retry-score`, post()),
  audit: (id: string) => call<AuditEvent[]>(`/applications/${id}/audit`),
  quality: () => call<Quality>('/quality'),
  decide: (id: string, body: DecisionInput) => call<DecisionRecord>(`/applications/${id}/decision`, post(body)),
  retryLos: (id: string) => call<DecisionRecord>(`/applications/${id}/decision/retry-los`, post()),
  editMemo: (id: string, edited_text: string) => call<{ status: string }>(`/applications/${id}/memo/edit`, post({ edited_text })),
  editRequest: (id: string, body: { subject?: string; body?: string }) =>
    call<RequestDraft>(`/applications/${id}/request`, { method: 'PATCH', body: JSON.stringify(body) }),
  handOff: (id: string) => call<RequestDraft>(`/applications/${id}/request/hand-off`, post()),
}
