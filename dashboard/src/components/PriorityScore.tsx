// Priority score (0–100) with an explanation tooltip (hover or keyboard focus): the points each
// component contributed, its weight and how it is scored (BUILD_PLAN 8.3, Phase 9 item 2).
import { useId } from 'react'
import { PRIORITY_FORMULA, priorityParts, priorityText, priorityTone } from '../lib/priority'
import './insights.css'

type Props = {
  score: number | null | undefined
  breakdown?: Partial<Record<string, number>> | null
  /** open the tooltip towards the left (right-aligned cells) */
  alignRight?: boolean
}

export function PriorityScore({ score, breakdown, alignRight }: Props) {
  const tipId = useId()
  const has = typeof score === 'number' && Number.isFinite(score)
  return (
    <span className="prio" data-testid="priority-score">
      <button
        type="button"
        className={`prio-score prio-${priorityTone(score)}`}
        aria-label={priorityText(score, breakdown)}
        aria-describedby={tipId}
        // inside clickable table rows: explaining the score must not open the incident
        onClick={(e) => e.stopPropagation()}
      >
        {has ? Math.round(score) : '—'}
      </button>
      <span role="tooltip" id={tipId} className={`prio-tip${alignRight ? ' prio-tip-right' : ''}`}>
        <strong>{has ? `Priority ${score.toFixed(1)} / 100` : 'No priority yet'}</strong>
        <ul>
          {priorityParts(breakdown).map((p) => (
            <li key={p.key}>
              <span>{p.label}</span>
              <span className="prio-bar" aria-hidden="true">
                <span style={{ width: `${(p.points / p.max) * 100}%` }} />
              </span>
              <span className="prio-pts">
                {p.points.toFixed(1)}/{p.max}
              </span>
              <span className="prio-help">{p.help}</span>
            </li>
          ))}
        </ul>
        <span className="prio-formula">{PRIORITY_FORMULA}. The incident queue is sorted by it.</span>
      </span>
    </span>
  )
}
