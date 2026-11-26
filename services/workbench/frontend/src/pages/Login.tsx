import { useState, type FormEvent } from 'react'
import { api, setToken } from '../api'
import type { Me } from '../types'

export default function LoginPage({ onLogin }: { onLogin: (me: Me) => void }) {
  const [userId, setUserId] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const r = await api.login(userId.trim(), password)
      setToken(r.token)
      onLogin(r.user)
    } catch (err) {
      setError((err as Error).message || 'Sign-in failed')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="login">
      <form className="card" onSubmit={submit}>
        <h2>Sign in</h2>
        <p className="muted" style={{ margin: '0 0 12px' }}>Northbridge Bank · SME Loan Copilot underwriter workbench</p>
        <label className="field" htmlFor="uid">User ID</label>
        <input id="uid" type="text" autoComplete="username" value={userId} onChange={(e) => setUserId(e.target.value)} autoFocus />
        <label className="field" htmlFor="pwd">Password</label>
        <input id="pwd" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
        {error && <div className="banner bad" style={{ marginTop: 10, marginBottom: 0 }}>{error}</div>}
        <button className="btn approve" type="submit" disabled={busy || !userId.trim() || !password}>Sign in</button>
        <p className="muted" style={{ fontSize: 12, marginBottom: 0 }}>
          Demo logins (password <b>demo123</b>): <b>uw-01</b> underwriter · <b>analyst-01</b> analyst · <b>compliance-01</b> compliance (read-only)
        </p>
      </form>
    </div>
  )
}
