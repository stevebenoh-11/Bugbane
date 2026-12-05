import { Card, TierBadge } from '../../components/ui'
import { fmtParams, fmtValue } from './logic'
import type { Plan, Simulation } from './types'

export function SimulationDiff({ simulation }: { simulation?: Simulation | null }) {
  if (!simulation) return null
  return (
    <div className="inc-sim">
      <h4 className="inc-subhead">Dry-run simulation</h4>
      {simulation.changes.length === 0 ? (
        <p className="inc-muted">No changes.</p>
      ) : (
        <table className="inc-table inc-diff">
          <thead>
            <tr>
              <th>Target</th>
              <th>Field</th>
              <th>Before</th>
              <th>After</th>
            </tr>
          </thead>
          <tbody>
            {simulation.changes.map((c, i) => (
              <tr key={`${c.target}-${c.field}-${i}`}>
                <td>{c.target}</td>
                <td>{c.field}</td>
                <td className="inc-diff-before">− {fmtValue(c.before)}</td>
                <td className="inc-diff-after">+ {fmtValue(c.after)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {simulation.warnings.length > 0 && (
        <ul className="inc-warnings">
          {simulation.warnings.map((w) => (
            <li key={w}>⚠ {w}</li>
          ))}
        </ul>
      )}
    </div>
  )
}

const DECISION_LABEL: Record<string, string> = {
  auto: 'auto-execute',
  approval: 'needs approval',
  deny: 'denied',
}

export function PlanCard({ plan }: { plan: Plan }) {
  return (
    <article className="inc-plan" data-testid={`plan-${plan.id}`}>
      <div className="inc-plan-head">
        <strong>{plan.id}</strong>
        {plan.hypothesis_id && <span className="inc-muted inc-small">for {plan.hypothesis_id}</span>}
        <TierBadge tier={plan.risk_tier} />
        <span className={`inc-chip inc-decision-${plan.policy_decision}`}>
          policy: {DECISION_LABEL[plan.policy_decision] ?? plan.policy_decision}
        </span>
      </div>
      <ol className="inc-steps">
        {plan.steps.map((s, i) => (
          <li key={`${s.action_id}-${i}`}>
            <code>{s.action_id}</code>
            {Object.keys(s.params ?? {}).length > 0 && <span className="inc-muted"> ({fmtParams(s.params)})</span>}
            {s.rationale && <div className="inc-small">{s.rationale}</div>}
          </li>
        ))}
      </ol>
      {plan.policy_reasons.length > 0 && (
        <>
          <h4 className="inc-subhead">Policy reasons</h4>
          <ul className="inc-reasons">
            {plan.policy_reasons.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </>
      )}
      {plan.success_criteria && plan.success_criteria.length > 0 && (
        <>
          <h4 className="inc-subhead">Success criteria</h4>
          <ul className="inc-reasons">
            {plan.success_criteria.map((c) => (
              <li key={`${c.service ?? ''}.${c.signal}`}>
                {c.label ? `${c.label} ` : ''}
                <span className={c.label ? 'inc-muted inc-small' : undefined}>
                  {[c.service, c.signal].filter(Boolean).join('.')} {c.op} {String(c.threshold ?? c.value ?? '')}
                  {c.window_s ? ` over ${c.window_s} s` : ''}
                </span>
              </li>
            ))}
          </ul>
        </>
      )}
      <SimulationDiff simulation={plan.simulation} />
    </article>
  )
}

export function Plans({ plans }: { plans: readonly Plan[] }) {
  return (
    <Card title={`Action plan${plans.length > 1 ? `s (${plans.length})` : ''}`}>
      {plans.length === 0 ? (
        <p className="inc-muted">No plan yet.</p>
      ) : (
        plans.map((p) => <PlanCard key={p.id} plan={p} />)
      )}
    </Card>
  )
}
