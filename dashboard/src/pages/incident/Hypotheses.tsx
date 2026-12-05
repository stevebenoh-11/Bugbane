import { Bar, Card } from '../../components/ui'
import { pct } from './logic'
import type { Claim, Hypothesis, RootCandidate } from './types'

export function ClaimRow({ claim }: { claim: Claim }) {
  return (
    <li className={claim.verified ? 'inc-claim inc-claim-ok' : 'inc-claim inc-claim-bad'}>
      <span
        className="inc-claim-mark"
        aria-label={claim.verified ? 'verified' : 'not verified'}
        title={claim.verified ? 'Grounded in evidence' : 'Not grounded'}
      >
        {claim.verified ? '✓' : '✗'}
      </span>
      <span className="inc-claim-text">{claim.text}</span>
      <a className="inc-ref" href={`#ev-${claim.evidence_id}`}>
        {claim.evidence_id}
      </a>
      {!claim.verified && claim.reason && <span className="inc-claim-reason">— {claim.reason}</span>}
    </li>
  )
}

function Component({ label, value, weight }: { label: string; value: number | null | undefined; weight: string }) {
  return (
    <div className="inc-conf-row">
      <span className="inc-conf-label">
        {label} <span className="inc-muted">({weight})</span>
      </span>
      {typeof value === 'number' ? (
        <Bar value={value} max={1} label={pct(value)} />
      ) : (
        <span className="inc-muted">n/a</span>
      )}
    </div>
  )
}

export function HypothesisCard({ h }: { h: Hypothesis }) {
  const verified = h.claims.filter((c) => c.verified).length
  return (
    <article className={`inc-hyp inc-hyp-${h.status}`} data-testid={`hypothesis-${h.id}`}>
      <div className="inc-hyp-head">
        <span className="inc-hyp-rank">#{h.rank}</span>
        <strong>{h.root_service}</strong>
        <span className="inc-chip">{h.category}</span>
        <span className={`inc-chip inc-status-${h.status}`}>{h.status}</span>
        <span className="inc-muted inc-small">{h.id}</span>
      </div>
      <p className="inc-hyp-expl">{h.explanation}</p>
      <div className="inc-conf">
        <div className="inc-conf-row inc-conf-final">
          <span className="inc-conf-label">Final confidence</span>
          <Bar value={h.final_confidence} max={1} label={pct(h.final_confidence)} />
        </div>
        <Component label="LLM" value={h.llm_confidence} weight="0.35" />
        <Component label="Grounding" value={h.grounding_score} weight="0.25" />
        <Component label="Heuristic agreement" value={h.heuristic_agreement} weight="0.25" />
        <Component label="KB match" value={h.kb_match} weight="0.15" />
      </div>
      {h.claims.length > 0 && (
        <>
          <h4 className="inc-subhead">
            Grounded claims ({verified}/{h.claims.length} verified)
          </h4>
          <ul className="inc-claims">
            {h.claims.map((c, i) => (
              <ClaimRow key={`${c.evidence_id}-${i}`} claim={c} />
            ))}
          </ul>
        </>
      )}
    </article>
  )
}

export function Hypotheses({
  hypotheses,
  rcaStatus,
  missing,
  candidates,
}: {
  hypotheses: readonly Hypothesis[]
  rcaStatus?: string | null
  missing?: readonly string[]
  candidates?: readonly RootCandidate[]
}) {
  const sorted = [...hypotheses].sort((a, b) => a.rank - b.rank)
  return (
    <Card
      title="Root cause hypotheses"
      actions={rcaStatus ? <span className={`inc-chip inc-rca-${rcaStatus}`}>{rcaStatus}</span> : undefined}
    >
      {rcaStatus === 'INCONCLUSIVE' && (
        <div className="inc-callout inc-callout-warn">
          RCA inconclusive (top confidence &lt; 50%): Sentinel will not act on its own.
          {missing && missing.length > 0 && (
            <ul>
              {missing.map((m) => (
                <li key={m}>{m}</li>
              ))}
            </ul>
          )}
        </div>
      )}
      {sorted.length === 0 ? (
        <p className="inc-muted">No hypotheses yet.</p>
      ) : (
        sorted.map((h) => <HypothesisCard key={h.id} h={h} />)
      )}
      {candidates && candidates.length > 0 && (
        <details className="inc-candidates">
          <summary>Deterministic root candidates ({candidates.length})</summary>
          <ul>
            {[...candidates]
              .sort((a, b) => a.rank - b.rank)
              .map((c) => (
                <li key={c.service}>
                  #{c.rank} <strong>{c.service}</strong> score {c.score.toFixed(2)} — {c.reasons.join(', ')}
                </li>
              ))}
          </ul>
        </details>
      )}
    </Card>
  )
}
