// Incident priority score (BUILD_PLAN 8.3): 0–100 = 35·severity + 25·criticality + 20·blast radius
// + 20·user-facing. The brain sends the points per component (`priority_breakdown`); this explains them.

export type PriorityKey = 'severity' | 'criticality' | 'blast_radius' | 'user_facing'

export interface PriorityPart {
  key: PriorityKey
  label: string
  points: number
  max: number
  help: string
}

export const PRIORITY_FORMULA = 'Priority 0–100 = 35·severity + 25·criticality + 20·blast radius + 20·user-facing'

const PARTS: readonly Omit<PriorityPart, 'points'>[] = [
  { key: 'severity', label: 'Severity', max: 35, help: 'critical 1.0 · warning 0.6 · info 0.3' },
  { key: 'criticality', label: 'Root criticality', max: 25, help: 'critical 1.0 · high 0.75 · medium 0.5 · low 0.25' },
  { key: 'blast_radius', label: 'Blast radius', max: 20, help: 'share of other services that call the root' },
  { key: 'user_facing', label: 'User-facing', max: 20, help: 'a user-facing service (gateway) is affected' },
]

/** The four components with their points (missing or non-finite → 0, clamped to 0..max). */
export function priorityParts(breakdown: Partial<Record<string, number>> | null | undefined): PriorityPart[] {
  return PARTS.map((p) => {
    const raw = breakdown?.[p.key]
    const points = typeof raw === 'number' && Number.isFinite(raw) ? Math.min(p.max, Math.max(0, raw)) : 0
    return { ...p, points }
  })
}

/** ≥ 75 bad, ≥ 50 warn, else ok; null → muted. */
export function priorityTone(score: number | null | undefined): 'bad' | 'warn' | 'ok' | 'muted' {
  if (typeof score !== 'number' || !Number.isFinite(score)) return 'muted'
  if (score >= 75) return 'bad'
  if (score >= 50) return 'warn'
  return 'ok'
}

/** One-line plain-text explanation (title attribute, aria-label). */
export function priorityText(score: number | null | undefined, breakdown?: Partial<Record<string, number>> | null): string {
  if (typeof score !== 'number' || !Number.isFinite(score)) return `No priority yet. ${PRIORITY_FORMULA}`
  if (!breakdown) return `Priority ${Math.round(score)}. ${PRIORITY_FORMULA}`
  const parts = priorityParts(breakdown)
    .map((p) => `${p.label.toLowerCase()} ${p.points.toFixed(1)}/${p.max}`)
    .join(' + ')
  return `Priority ${Math.round(score)} = ${parts}`
}
