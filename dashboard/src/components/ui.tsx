// Shared UI primitives (contract for every page, including the incident detail page).
import type { ReactNode } from 'react'
import { ApiError } from '../api/client'
import { fmtAbsolute, fmtDuration, fmtRelative, humanize } from '../lib/format'
import { useNow } from '../lib/useNow'

// Contract: pages import fmtDuration from here (implemented and unit-tested in lib/format.ts).
// oxlint-disable-next-line react/only-export-components
export { fmtDuration }

type CardProps = {
  title: ReactNode
  actions?: ReactNode
  children: ReactNode
  className?: string
}

export function Card({ title, actions, children, className }: CardProps) {
  return (
    <section className={className ? `card ${className}` : 'card'}>
      <header className="card-head">
        <h2>{title}</h2>
        {actions && <div className="card-actions">{actions}</div>}
      </header>
      <div className="card-body">{children}</div>
    </section>
  )
}

const SEVERITIES = new Set(['critical', 'high', 'medium', 'low'])
// Anomaly severities (info/warning/critical) map onto the same palette.
const SEVERITY_ALIAS: Record<string, string> = { warning: 'medium', info: 'low' }

export function SeverityBadge({ severity }: { severity: string | null | undefined }) {
  if (!severity) return <span className="badge tone-muted">n/a</span>
  const key = SEVERITY_ALIAS[severity] ?? severity
  const cls = SEVERITIES.has(key) ? `sev-${key}` : 'tone-muted'
  return <span className={`badge ${cls}`}>{severity}</span>
}

const STATE_TONE: Record<string, string> = {
  OPEN: 'tone-warn',
  INVESTIGATING: 'tone-accent',
  DIAGNOSED: 'tone-accent',
  AWAITING_APPROVAL: 'tone-warn',
  REMEDIATING: 'tone-accent',
  VERIFYING: 'tone-accent',
  RESOLVED: 'tone-ok',
  ESCALATED: 'tone-bad',
  FAILED: 'tone-bad',
}

export function StateBadge({ state }: { state: string | null | undefined }) {
  if (!state) return <span className="badge tone-muted">n/a</span>
  return <span className={`badge ${STATE_TONE[state] ?? 'tone-muted'}`}>{humanize(state)}</span>
}

const TIER_TONE: Record<string, string> = {
  T0: 'tone-muted',
  T1: 'tone-ok',
  T2: 'tone-warn',
  T3: 'tone-bad',
}
const TIER_TITLE: Record<string, string> = {
  T0: 'T0: always allowed (notify)',
  T1: 'T1: automatic when confidence ≥ 0.7',
  T2: 'T2: needs human approval',
  T3: 'T3: forbidden',
}

export function TierBadge({ tier }: { tier: string | null | undefined }) {
  if (!tier) return <span className="badge tone-muted">n/a</span>
  return (
    <span className={`badge ${TIER_TONE[tier] ?? 'tone-muted'}`} title={TIER_TITLE[tier]}>
      {tier}
    </span>
  )
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>
}

export function ErrorBanner({ error }: { error: ApiError | Error | null | undefined }) {
  if (!error) return null
  const code = error instanceof ApiError ? error.code : error.name
  return (
    <div className="error-banner" role="alert">
      <code>{code}</code>
      <span>{error.message}</span>
    </div>
  )
}

export function Spinner() {
  return <span className="spinner" role="status" aria-label="Loading" />
}

export function RelativeTime({ ts }: { ts: string | null | undefined }) {
  const now = useNow(5000)
  if (!ts) return <span className="muted">—</span>
  return (
    <time dateTime={ts} title={fmtAbsolute(ts)} className="nowrap">
      {fmtRelative(ts, now)}
    </time>
  )
}

type BarProps = { value: number | null | undefined; max?: number; label?: ReactNode }

/** Horizontal meter (default 0..1, e.g. confidence); green ≥ 70 %, amber ≥ 50 %, red below. */
export function Bar({ value, max = 1, label }: BarProps) {
  const has = typeof value === 'number' && Number.isFinite(value)
  const ratio = has && max > 0 ? Math.min(1, Math.max(0, value / max)) : 0
  const tone = !has ? '' : ratio >= 0.7 ? 'ok' : ratio >= 0.5 ? 'warn' : 'bad'
  const text = label ?? (has ? `${Math.round(ratio * 100)}%` : '—')
  return (
    <span
      className="bar"
      role="meter"
      aria-valuemin={0}
      aria-valuemax={max}
      aria-valuenow={has ? value : undefined}
    >
      <span className="bar-track">
        <span className={`bar-fill ${tone}`} style={{ width: `${ratio * 100}%`, display: 'block' }} />
      </span>
      <span className="bar-label">{text}</span>
    </span>
  )
}
