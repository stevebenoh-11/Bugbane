import { describe, expect, it } from 'vitest'
import type { AnomalyItem } from '../api/insights'
import type { Prediction } from '../pages/incident/types'
import { incident } from '../test/fixtures'
import { predictionRows, predictionView, secondsUntil } from './prediction'
import { PRIORITY_FORMULA, priorityParts, priorityText, priorityTone } from './priority'

const NOW = Date.parse('2026-12-05T10:20:00Z')

function prediction(over: Partial<Prediction> = {}): Prediction {
  return {
    anomaly_id: 'AN-0001',
    service: 'orders',
    signal: 'mem_mb',
    resource: 'memory',
    status: 'active',
    eta_s: 220,
    exhausts_at: '2026-12-05T10:23:40Z',
    remaining_s: 220,
    limit: 256,
    predicted_at: '2026-12-05T10:20:00Z',
    explanation: 'memory trend reaches the 256 MB limit in ~3m 40s',
    preempted_by: null,
    preempted_action: null,
    preempted_at: null,
    margin_s: null,
    ...over,
  }
}

function anomaly(over: Partial<AnomalyItem> = {}): AnomalyItem {
  return {
    id: 'AN-0001',
    service: 'orders',
    signal: 'mem_mb',
    detector: 'predictive',
    kind: 'predicted',
    severity: 'warning',
    eta_s: 220,
    exhausts_at: '2026-12-05T10:23:40Z',
    threshold: 256,
    explanation: 'memory trend reaches the limit',
    started_at: '2026-12-05T10:19:00Z',
    ended_at: null,
    incident_id: 'INC-0001',
    ...over,
  }
}

describe('priority', () => {
  it('clamps the components and fills missing ones with 0', () => {
    const parts = priorityParts({ severity: 35, criticality: 99, blast_radius: -3 })
    expect(parts.map((p) => [p.key, p.points])).toEqual([
      ['severity', 35],
      ['criticality', 25],
      ['blast_radius', 0],
      ['user_facing', 0],
    ])
  })

  it('maps the score to a tone', () => {
    expect(priorityTone(80)).toBe('bad')
    expect(priorityTone(50)).toBe('warn')
    expect(priorityTone(49.9)).toBe('ok')
    expect(priorityTone(null)).toBe('muted')
  })

  it('explains the score in one line', () => {
    expect(priorityText(72.5, { severity: 35, criticality: 18.75, blast_radius: 8.75, user_facing: 10 })).toBe(
      'Priority 73 = severity 35.0/35 + root criticality 18.8/25 + blast radius 8.8/20 + user-facing 10.0/20',
    )
    expect(priorityText(null)).toBe(`No priority yet. ${PRIORITY_FORMULA}`)
    expect(priorityText(40, null)).toBe(`Priority 40. ${PRIORITY_FORMULA}`)
  })
})

describe('prediction', () => {
  it('counts down to the deadline, never below zero', () => {
    expect(secondsUntil('2026-12-05T10:23:40Z', NOW)).toBe(220)
    expect(secondsUntil('2026-12-05T10:00:00Z', NOW)).toBe(0)
    expect(secondsUntil('garbage', NOW)).toBeNull()
    expect(secondsUntil(null, NOW)).toBeNull()
  })

  it('shows "Predicted memory exhaustion in …" while active', () => {
    const v = predictionView(prediction(), NOW)
    expect(v.headline).toBe('Predicted memory exhaustion in 3m 40s')
    expect(v.tone).toBe('warn')
    expect(predictionView(prediction(), NOW + 120_000).tone).toBe('bad')
    expect(predictionView(prediction(), NOW + 600_000).headline).toBe('orders memory exhaustion imminent')
  })

  it('describes how the prediction ended', () => {
    const averted = predictionView(
      prediction({ status: 'averted', preempted_action: 'restart_service', preempted_by: 'ACT-0001', margin_s: 190 }),
      NOW,
    )
    expect(averted.tone).toBe('ok')
    expect(averted.headline).toBe('orders memory exhaustion averted')
    expect(averted.detail).toBe('Pre-emptive restart_service (ACT-0001) ran 3m 10s before the predicted limit.')
    expect(predictionView(prediction({ status: 'exhausted' }), NOW).headline).toBe('orders memory limit reached')
    expect(predictionView(prediction({ status: 'cleared' }), NOW).tone).toBe('muted')
  })

  it('lists open predicted anomalies soonest first, joined with the incident state', () => {
    const rows = predictionRows(
      [
        anomaly({ id: 'AN-0003', service: 'payments', exhausts_at: '2026-12-05T10:25:00Z', incident_id: null }),
        anomaly(),
        anomaly({ id: 'AN-0004', kind: 'observed' }),
        anomaly({ id: 'AN-0005', ended_at: '2026-12-05T10:21:00Z' }),
      ],
      [incident({ id: 'INC-0001', state: 'REMEDIATING' })],
    )
    expect(rows.map((r) => r.anomalyId)).toEqual(['AN-0001', 'AN-0003'])
    expect(rows[0]).toMatchObject({ incidentId: 'INC-0001', incidentState: 'REMEDIATING', fixing: true })
    expect(rows[1]).toMatchObject({ incidentId: null, fixing: false })
  })
})
