// Pure helpers for the incident detail page (unit-tested in incident.test.tsx).
import type { LiveMessage } from '../../live/live'
import type {
  IncidentDetail,
  Plan,
  TimelineEntry,
  TraceItem,
  Verification,
} from './types'

// ---------------------------------------------------------------- live event filters

/** Events that make the incident detail stale. */
export const DETAIL_EVENTS = [
  'incident.updated',
  'approval.requested',
  'action.executed',
  'verification.update',
] as const

function field(data: unknown, key: string): unknown {
  return data && typeof data === 'object' ? (data as Record<string, unknown>)[key] : undefined
}

/**
 * Does a live message concern incident `id`? `actionIds` are the incident's ledger action ids
 * (`verification.update` carries `action_id`, not always `incident_id`).
 */
export function detailEventMatches(
  msg: LiveMessage,
  id: string,
  actionIds: ReadonlySet<string>,
): boolean {
  const d = msg.data
  switch (msg.type) {
    case 'incident.updated':
      return field(d, 'id') === id
    case 'approval.requested':
    case 'action.executed':
      return field(d, 'incident_id') === id
    case 'verification.update': {
      if (field(d, 'incident_id') === id) return true
      const actionId = field(d, 'action_id')
      return typeof actionId === 'string' && actionIds.has(actionId)
    }
    default:
      return false
  }
}

/** `agent.trace` events carry the trace item plus `incident_id`. */
export function traceEventMatches(msg: LiveMessage, id: string): boolean {
  return msg.type === 'agent.trace' && field(msg.data, 'incident_id') === id
}

/** Merge fetched trace items with live-pushed ones, de-duplicated by `seq`, sorted ascending. */
export function mergeTrace(fetched: readonly TraceItem[], live: readonly TraceItem[]): TraceItem[] {
  const bySeq = new Map<number, TraceItem>()
  for (const t of fetched) bySeq.set(t.seq, t)
  for (const t of live) if (!bySeq.has(t.seq)) bySeq.set(t.seq, t)
  return [...bySeq.values()].sort((a, b) => a.seq - b.seq)
}

/**
 * Overlay live (`verification.update`) objects on the fetched ones. A live object wins while the
 * fetched copy is still `pending` (or absent); once the detail has a final outcome it is trusted.
 */
export function mergeVerifications(
  fetched: readonly Verification[],
  live: Readonly<Record<string, Verification>>,
): Verification[] {
  const out = fetched.map((v) => {
    const l = live[v.id]
    return l && v.outcome === 'pending' ? l : v
  })
  const known = new Set(fetched.map((v) => v.id))
  for (const [vid, l] of Object.entries(live)) if (!known.has(vid)) out.push(l)
  return out
}

// ---------------------------------------------------------------- forms

export const REASON_MIN = 5
export const REASON_MAX = 500

/** Approval / undo reasons are required, 5–500 chars (docs/API.md). Returns an error or null. */
export function reasonError(reason: string): string | null {
  const r = reason.trim()
  if (r.length === 0) return 'A reason is required.'
  if (r.length < REASON_MIN) return `Reason must be at least ${REASON_MIN} characters.`
  if (r.length > REASON_MAX) return `Reason must be at most ${REASON_MAX} characters.`
  return null
}

// ---------------------------------------------------------------- timeline

export interface Stage {
  key: string
  label: string
  kinds: readonly string[]
}

export const STAGES: readonly Stage[] = [
  { key: 'detected', label: 'Detected', kinds: ['detected'] },
  { key: 'correlated', label: 'Correlated', kinds: ['correlated'] },
  { key: 'investigating', label: 'Investigating', kinds: ['investigating'] },
  { key: 'diagnosed', label: 'Diagnosed', kinds: ['diagnosed'] },
  {
    key: 'planned',
    label: 'Planned / approval',
    kinds: ['planned', 'approval_requested', 'approved', 'rejected', 'approval_expired'],
  },
  { key: 'executed', label: 'Executed', kinds: ['executed', 'undone'] },
  { key: 'verifying', label: 'Verifying', kinds: ['verifying', 'verification_failed'] },
  { key: 'resolved', label: 'Verified / resolved', kinds: ['verified', 'resolved'] },
]

/**
 * PDSA stage of a timeline step (AdoptionLab.AI methodology, docs/ADOPTION.md, D-085). A label
 * only: it changes no behaviour. Plan = understand and choose an action; Do = execute it;
 * Study = verify it against the SLOs; Act = keep (resolve + record in the KB) or adjust (undo,
 * escalate, next plan).
 */
export type PdsaStage = 'Plan' | 'Do' | 'Study' | 'Act'

const PDSA: Readonly<Record<string, PdsaStage>> = {
  detected: 'Plan',
  correlated: 'Plan',
  investigating: 'Plan',
  security_flag: 'Plan',
  diagnosed: 'Plan',
  planned: 'Plan',
  approval_requested: 'Plan',
  approved: 'Plan',
  rejected: 'Plan',
  approval_expired: 'Plan',
  executed: 'Do',
  verifying: 'Study',
  verified: 'Study',
  verification_failed: 'Study',
  undone: 'Act',
  resolved: 'Act',
  escalated: 'Act',
}

/** The PDSA stage of a timeline kind, or null for a kind this dashboard does not know. */
export function pdsaStage(kind: string): PdsaStage | null {
  return PDSA[kind] ?? null
}

export type StageStatus = 'done' | 'current' | 'todo' | 'failed'

/** Status of each pipeline stage, derived from the timeline kinds seen so far. */
export function stageStatuses(
  timeline: readonly TimelineEntry[],
  state: string,
): Record<string, StageStatus> {
  const seen = new Set(timeline.map((t) => t.kind))
  let last = -1
  STAGES.forEach((s, i) => {
    if (s.kinds.some((k) => seen.has(k))) last = i
  })
  const terminalBad = state === 'ESCALATED' || state === 'FAILED'
  const out: Record<string, StageStatus> = {}
  STAGES.forEach((s, i) => {
    if (i < last) out[s.key] = 'done'
    else if (i === last) {
      const finished = s.key === 'resolved' || state === 'RESOLVED'
      out[s.key] = terminalBad ? 'failed' : finished ? 'done' : 'current'
    } else out[s.key] = 'todo'
  })
  return out
}

export const TIMELINE_ICONS: Record<string, string> = {
  detected: '◉',
  correlated: '⛓',
  investigating: '🔍',
  diagnosed: '🧠',
  planned: '📋',
  approval_requested: '✋',
  approved: '👍',
  rejected: '⛔',
  approval_expired: '⌛',
  executed: '⚙',
  verifying: '📈',
  verified: '✅',
  verification_failed: '❌',
  undone: '↩',
  resolved: '🏁',
  escalated: '🚨',
  security_flag: '🛡',
}

export function timelineIcon(kind: string): string {
  return TIMELINE_ICONS[kind] ?? '•'
}

export function timelineTone(kind: string): 'ok' | 'warn' | 'bad' | 'neutral' {
  if (['verified', 'resolved', 'approved'].includes(kind)) return 'ok'
  if (['approval_requested', 'undone', 'verifying'].includes(kind)) return 'warn'
  if (['rejected', 'approval_expired', 'verification_failed', 'escalated', 'security_flag'].includes(kind))
    return 'bad'
  return 'neutral'
}

// ---------------------------------------------------------------- verification charts

export interface ChartPoint {
  /** seconds relative to the action (pre-action snapshot time, else verification start) */
  t: number
  before?: number
  after?: number
}

export interface ChartSeries {
  key: string
  service: string
  signal: string
  pre: number | null
  threshold: number | null
  points: ChartPoint[]
}

/** Pre-action values can be strings (health: "healthy"); health samples are 1.0 healthy, 0.0 not. */
export function toNumber(v: unknown): number | null {
  if (typeof v === 'number') return Number.isFinite(v) ? v : null
  if (typeof v === 'string') {
    if (v === 'healthy') return 1
    if (v === 'unhealthy' || v === 'down' || v === 'stopped' || v === 'exited') return 0
    const n = Number(v)
    return v.trim() !== '' && Number.isFinite(n) ? n : null
  }
  return null
}

/**
 * One series per `samples` key: a "before" point at the pre-action snapshot followed by the
 * "after" samples, x in seconds since the action. `plan` (optional) supplies numeric thresholds.
 */
export function buildChartSeries(v: Verification, plan?: Plan | null): ChartSeries[] {
  const pre = v.pre_action ?? {}
  const preTs = typeof pre.ts === 'string' ? Date.parse(pre.ts) : NaN
  const startTs = Date.parse(v.started_at)
  const keys = Object.keys(v.samples ?? {}).sort()
  let t0 = Number.isFinite(preTs) ? preTs : startTs
  if (!Number.isFinite(t0)) {
    const first = keys.flatMap((k) => v.samples[k] ?? []).map((s) => Date.parse(s[0]))
    t0 = first.length ? Math.min(...first) : 0
  }
  const secs = (ms: number) => Math.round((ms - t0) / 100) / 10

  return keys.map((key) => {
    const dot = key.indexOf('.')
    const service = dot >= 0 ? key.slice(0, dot) : key
    const signal = dot >= 0 ? key.slice(dot + 1) : ''
    const preVal = toNumber(pre[key])
    const points: ChartPoint[] = []
    if (preVal !== null) points.push({ t: Number.isFinite(preTs) ? secs(preTs) : 0, before: preVal })
    const after = (v.samples[key] ?? [])
      .map(([ts, val]) => ({ t: secs(Date.parse(ts)), after: toNumber(val) }))
      .filter((p): p is { t: number; after: number } => Number.isFinite(p.t) && p.after !== null)
      .sort((a, b) => a.t - b.t)
    points.push(...after)
    const crit = plan?.success_criteria?.find(
      (c) => (c.service ?? service) === service && c.signal === signal,
    )
    const threshold = crit && typeof crit.threshold === 'number' ? crit.threshold : null
    return { key, service, signal, pre: preVal, threshold, points }
  })
}

// ---------------------------------------------------------------- misc

export function pct(v: number | null | undefined): string {
  return typeof v === 'number' && Number.isFinite(v) ? `${Math.round(v * 100)}%` : '—'
}

export function fmtParams(params: Record<string, unknown> | undefined | null): string {
  if (!params) return ''
  return Object.entries(params)
    .map(([k, v]) => `${k}=${typeof v === 'string' ? v : JSON.stringify(v)}`)
    .join(', ')
}

export function fmtValue(v: unknown): string {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'string') return v
  if (typeof v === 'number') return Number.isInteger(v) ? String(v) : v.toFixed(2)
  return JSON.stringify(v)
}

export function actionIdSet(detail: IncidentDetail | undefined): Set<string> {
  return new Set((detail?.actions ?? []).map((a) => a.id))
}
