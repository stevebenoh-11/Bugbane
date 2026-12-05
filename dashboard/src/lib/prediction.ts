// Predicted resource exhaustion (Phase 9): countdown text for the incident detail and the Overview.
import type { AnomalyItem } from '../api/insights'
import type { IncidentSummary } from '../api/types'
import type { Prediction } from '../pages/incident/types'
import { fmtDuration } from './format'

/** Seconds from `now` (ms) until `ts`, never negative; null for a bad timestamp. */
export function secondsUntil(ts: string | null | undefined, now: number): number | null {
  if (!ts) return null
  const t = Date.parse(ts)
  if (Number.isNaN(t)) return null
  return Math.max(0, (t - now) / 1000)
}

export interface PredictionView {
  tone: 'bad' | 'warn' | 'ok' | 'muted'
  icon: string
  headline: string
  detail: string
}

/** Headline + detail for the incident's `prediction` block at time `now` (ms). */
export function predictionView(p: Prediction, now: number): PredictionView {
  const resource = p.resource || 'resource'
  const left = secondsUntil(p.exhausts_at, now)
  if (p.status === 'averted') {
    const action = p.preempted_action ?? 'action'
    const by = p.preempted_by ? ` (${p.preempted_by})` : ''
    return {
      tone: 'ok',
      icon: '✅',
      headline: `${p.service} ${resource} exhaustion averted`,
      detail: `Pre-emptive ${action}${by} ran ${fmtDuration(p.margin_s)} before the predicted limit.`,
    }
  }
  if (p.status === 'exhausted') {
    return {
      tone: 'bad',
      icon: '💥',
      headline: `${p.service} ${resource} limit reached`,
      detail: 'The container was OOM-killed after the prediction.',
    }
  }
  if (p.status === 'cleared') {
    return {
      tone: 'muted',
      icon: '〰',
      headline: `${p.service} ${resource} prediction cleared`,
      detail: 'The trend stopped before the limit; no pre-emptive action was needed.',
    }
  }
  const urgent = left !== null && left < 120
  return {
    tone: urgent ? 'bad' : 'warn',
    icon: '⏳',
    headline:
      left === null || left <= 0
        ? `${p.service} ${resource} exhaustion imminent`
        : `Predicted ${resource} exhaustion in ${fmtDuration(left)}`,
    detail: p.explanation,
  }
}

export interface PredictionRow {
  anomalyId: string
  service: string
  incidentId: string | null
  incidentState: string | null
  exhaustsAt: string
  explanation: string
  /** a pre-emptive fix is running or done (incident remediating, verifying or resolved) */
  fixing: boolean
}

const FIXING = new Set(['REMEDIATING', 'VERIFYING', 'RESOLVED'])

/** Open predicted anomalies (soonest deadline first) joined with their incident's state. */
export function predictionRows(
  anomalies: readonly AnomalyItem[],
  incidents: readonly IncidentSummary[],
): PredictionRow[] {
  const states = new Map(incidents.map((i) => [i.id, i.state]))
  return anomalies
    .filter((a) => a.kind === 'predicted' && !a.ended_at && typeof a.exhausts_at === 'string')
    .map((a) => {
      const state = a.incident_id ? (states.get(a.incident_id) ?? null) : null
      return {
        anomalyId: a.id,
        service: a.service,
        incidentId: a.incident_id,
        incidentState: state,
        exhaustsAt: a.exhausts_at as string,
        explanation: a.explanation,
        fixing: state !== null && FIXING.has(state),
      }
    })
    .sort((a, b) => a.exhaustsAt.localeCompare(b.exhaustsAt))
}
