import { Card, RelativeTime } from '../../components/ui'
import { STAGES, pdsaStage, stageStatuses, timelineIcon, timelineTone } from './logic'
import type { TimelineEntry } from './types'

export function Timeline({ entries, state }: { entries: readonly TimelineEntry[]; state: string }) {
  const statuses = stageStatuses(entries, state)
  const sorted = [...entries].sort((a, b) => Date.parse(a.ts) - Date.parse(b.ts))
  return (
    <Card title="Timeline">
      <div data-testid="incident-timeline">
        <ol className="inc-stages" aria-label="Incident progress">
          {STAGES.map((s) => (
            <li key={s.key} className={`inc-stage inc-stage-${statuses[s.key] ?? 'todo'}`}>
              <span className="inc-stage-dot" aria-hidden="true" />
              <span className="inc-stage-label">{s.label}</span>
            </li>
          ))}
        </ol>
        {sorted.length === 0 ? (
          <p className="inc-muted">No timeline events yet.</p>
        ) : (
          <ol className="inc-timeline">
            {sorted.map((e, i) => {
              // PDSA label (AdoptionLab.AI methodology, docs/ADOPTION.md): display only.
              const pdsa = pdsaStage(e.kind)
              return (
                <li key={`${e.ts}-${e.kind}-${i}`} className={`inc-tl inc-tone-${timelineTone(e.kind)}`}>
                  <span className="inc-tl-icon" aria-hidden="true">
                    {timelineIcon(e.kind)}
                  </span>
                  <span
                    className={pdsa ? `inc-pdsa inc-pdsa-${pdsa.toLowerCase()}` : 'inc-pdsa'}
                    title={pdsa ? `PDSA stage: ${pdsa}` : undefined}
                  >
                    {pdsa ?? ''}
                  </span>
                  <span className="inc-tl-kind">{e.kind.replace(/_/g, ' ')}</span>
                  <span className="inc-tl-msg">
                    {e.message}
                    {e.ref && <span className="inc-ref"> · {e.ref}</span>}
                  </span>
                  <span className="inc-tl-ts" title={e.ts}>
                    <RelativeTime ts={e.ts} />
                  </span>
                </li>
              )
            })}
          </ol>
        )}
      </div>
    </Card>
  )
}
