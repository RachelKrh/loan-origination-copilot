import { useEffect, useState, useSyncExternalStore } from 'react'
import { api, getToken, setToken } from './api'
import AuditPage from './pages/Audit'
import CasePage from './pages/Case'
import LoginPage from './pages/Login'
import QualityPage from './pages/Quality'
import QueuePage from './pages/Queue'
import type { Me } from './types'
import { go, MeContext, Pill, Toast } from './ui'

type Route =
  | { name: 'queue' }
  | { name: 'case'; id: string; tab: string }
  | { name: 'audit'; id?: string }
  | { name: 'quality' }

const subscribe = (cb: () => void) => {
  window.addEventListener('hashchange', cb)
  return () => window.removeEventListener('hashchange', cb)
}

function parse(hash: string): Route {
  const p = hash.replace(/^#\/?/, '').split('/')
  if (p[0] === 'case' && p[1]) return { name: 'case', id: p[1], tab: p[2] || 'memo' }
  if (p[0] === 'audit') return { name: 'audit', id: p[1] || undefined }
  if (p[0] === 'quality') return { name: 'quality' }
  return { name: 'queue' }
}

const remember = (id: string) => sessionStorage.setItem('lastCase', id)
const lastCase = () => sessionStorage.getItem('lastCase') ?? undefined

export default function App() {
  const route = parse(useSyncExternalStore(subscribe, () => window.location.hash))
  const [me, setMe] = useState<Me | null>(null)
  const [authed, setAuthed] = useState<boolean>(() => !!getToken())

  useEffect(() => {
    const onAuth = () => {
      setAuthed(false)
      setMe(null)
    }
    window.addEventListener('auth-required', onAuth)
    return () => window.removeEventListener('auth-required', onAuth)
  }, [])

  useEffect(() => {
    if (authed && !me) api.me().then(setMe).catch(() => undefined)
  }, [authed, me])

  useEffect(() => {
    if (route.name === 'case') remember(route.id)
  }, [route])

  if (!authed) {
    return (
      <>
        <header>
          <div className="logo">Northbridge Bank</div>
          <div className="sub">SME Loan Copilot · Underwriter workbench</div>
        </header>
        <main><LoginPage onLogin={(u) => { setMe(u); setAuthed(true) }} /></main>
        <Toast />
      </>
    )
  }

  async function logout() {
    try {
      await api.logout()
    } catch {
      /* the token is dropped either way */
    }
    setToken(null)
    setMe(null)
    setAuthed(false)
  }

  const last = route.name === 'case' ? route.id : lastCase()
  const tabs: [string, string, boolean, () => void][] = [
    ['queue', 'Work queue', route.name === 'queue', () => go('/queue')],
    ['case', 'Application', route.name === 'case', () => go(last ? `/case/${last}` : '/queue')],
    ['audit', 'Audit trail', route.name === 'audit', () => go(last ? `/audit/${last}` : '/audit')],
    ['quality', 'Quality & trust', route.name === 'quality', () => go('/quality')],
  ]

  return (
    <MeContext.Provider value={me}>
      <header>
        <div className="logo">Northbridge Bank</div>
        <div className="sub">SME Loan Copilot · Underwriter workbench</div>
        <div className="sp" />
        <Pill kind="ai">AI-assisted drafting · you make every decision</Pill>
        <div className="sub">{me ? `${me.name} (${me.user_id}) · ${me.role}` : '…'}</div>
        <button className="btn inline logout" onClick={logout}>Log out</button>
      </header>
      <nav className="tabs">
        {tabs.map(([k, label, on, click]) => (
          <button key={k} className={on ? 'on' : ''} onClick={click}>{label}</button>
        ))}
      </nav>
      <main>
        {route.name === 'queue' && <QueuePage />}
        {route.name === 'case' && <CasePage key={route.id} id={route.id} tab={route.tab} />}
        {route.name === 'audit' && <AuditPage appId={route.id} />}
        {route.name === 'quality' && <QualityPage />}
      </main>
      <Toast />
    </MeContext.Provider>
  )
}
