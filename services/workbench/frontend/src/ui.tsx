import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import type { Me, PillKind } from './types'

export const MeContext = createContext<Me | null>(null)
export const useMe = () => useContext(MeContext)

export function Pill({ kind, children }: { kind: PillKind; children: ReactNode }) {
  return <span className={`pill ${kind}`}>{children}</span>
}

export function Banner({ kind, lead, children }: { kind: 'info' | 'warn' | 'bad'; lead?: string; children: ReactNode }) {
  return (
    <div className={`banner ${kind}`}>
      {lead && <b>{lead} </b>}
      {children}
    </div>
  )
}

export function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  return (
    <div className="modal-back" onClick={onClose}>
      <div className="modal" role="dialog" aria-label={title} onClick={(e) => e.stopPropagation()}>
        <button className="x" onClick={onClose} aria-label="Close">×</button>
        <h3>{title}</h3>
        {children}
      </div>
    </div>
  )
}

export function notify(message: string, kind: 'ok' | 'bad' = 'ok') {
  window.dispatchEvent(new CustomEvent('toast', { detail: { message, kind } }))
}

export function Toast() {
  const [t, setT] = useState<{ message: string; kind: 'ok' | 'bad' } | null>(null)
  useEffect(() => {
    let timer: number | undefined
    const on = (e: Event) => {
      setT((e as CustomEvent).detail)
      window.clearTimeout(timer)
      timer = window.setTimeout(() => setT(null), 6000)
    }
    window.addEventListener('toast', on)
    return () => {
      window.removeEventListener('toast', on)
      window.clearTimeout(timer)
    }
  }, [])
  return t ? <div className={`toast ${t.kind === 'bad' ? 'bad' : ''}`} role="status">{t.message}</div> : null
}

export function useLoad<T>(fn: () => Promise<T>, deps: unknown[], pollMs?: (data: T | null) => number | null) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [tick, setTick] = useState(0)
  useEffect(() => {
    let live = true
    setError(null)
    fn()
      .then((d) => live && setData(d))
      .catch((e: Error) => live && setError(e.message))
    return () => {
      live = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick])
  const interval = pollMs ? pollMs(data) : null
  useEffect(() => {
    if (!interval) return
    const t = window.setTimeout(() => setTick((n) => n + 1), interval)
    return () => window.clearTimeout(t)
  }, [interval, data])
  return { data, error, reload: () => setTick((n) => n + 1) }
}

export const go = (path: string) => {
  window.location.hash = `#${path}`
}
