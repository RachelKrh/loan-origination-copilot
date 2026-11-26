export const inr = (n: number | null | undefined): string => (n == null ? '-' : `₹${Math.round(n).toLocaleString('en-IN')}`)

export function slaLeft(iso: string, now: number = Date.now()): string {
  const mins = Math.round((new Date(iso).getTime() - now) / 60000)
  const abs = Math.abs(mins)
  const d = Math.floor(abs / 1440)
  const h = Math.floor((abs % 1440) / 60)
  const text = d > 0 ? `${d}d ${h}h` : `${h}h ${abs % 60}m`
  return mins >= 0 ? `${text} left` : `overdue by ${text}`
}

export const whenShort = (iso: string | null | undefined): string =>
  iso ? new Date(iso).toLocaleString('en-IN', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }) : '-'

export const whenFull = (iso: string): string =>
  new Date(iso).toLocaleString('en-IN', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })

export function minutesSeconds(s: number | null | undefined): string {
  if (s == null) return '-'
  if (s < 60) return `${s.toFixed(1)} s`
  const total = Math.round(s)
  return `${Math.floor(total / 60)} min ${String(total % 60).padStart(2, '0')} s`
}

export const baseClause = (clause: string): string => clause.replace(/\(.*\)$/, '')
