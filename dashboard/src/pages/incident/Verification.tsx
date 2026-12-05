import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { Card, RelativeTime } from '../../components/ui'
import { buildChartSeries, fmtValue, type ChartSeries } from './logic'
import type { Action, Plan, Verification } from './types'

const OUTCOME: Record<string, { icon: string; label: string; cls: string }> = {
  pending: { icon: '⏳', label: 'verifying…', cls: 'warn' },
  success: { icon: '✅', label: 'success', cls: 'ok' },
  failed: { icon: '❌', label: 'failed', cls: 'bad' },
  worse: { icon: '⚠', label: 'worse — auto-undo', cls: 'bad' },
}

const AXIS = { fill: 'var(--muted)', fontSize: 11 }

export function SeriesChart({ series }: { series: ChartSeries }) {
  return (
    <figure className="inc-chart" aria-label={`${series.key} before and after the action`}>
      <figcaption>
        <strong>{series.key}</strong>
        <span className="inc-muted inc-small">
          {' '}
          before {series.pre === null ? '—' : fmtValue(series.pre)}
          {series.threshold !== null && ` · target ${fmtValue(series.threshold)}`}
        </span>
      </figcaption>
      <div className="inc-chart-box">
        <ResponsiveContainer width="100%" height={150}>
          <LineChart data={series.points} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
            <CartesianGrid stroke="var(--border)" strokeOpacity={0.5} vertical={false} />
            <XAxis
              dataKey="t"
              type="number"
              domain={['dataMin', 'dataMax']}
              tick={AXIS}
              stroke="var(--border)"
              tickFormatter={(v: number) => `${v}s`}
            />
            <YAxis tick={AXIS} stroke="var(--border)" width={44} domain={['auto', 'auto']} />
            <Tooltip
              contentStyle={{ background: 'var(--panel-2)', border: '1px solid var(--border)', color: 'var(--text)' }}
              labelStyle={{ color: 'var(--muted)' }}
              labelFormatter={(v) => `t = ${String(v)} s`}
            />
            <ReferenceLine x={0} stroke="var(--muted)" strokeDasharray="2 3" label={{ value: 'action', fill: 'var(--muted)', fontSize: 10, position: 'insideTopLeft' }} />
            {series.pre !== null && (
              <ReferenceLine y={series.pre} stroke="var(--muted)" strokeDasharray="5 4" />
            )}
            {series.threshold !== null && (
              <ReferenceLine
                y={series.threshold}
                stroke="var(--warn)"
                strokeDasharray="2 2"
                label={{ value: 'target', fill: 'var(--muted)', fontSize: 10, position: 'insideBottomRight' }}
              />
            )}
            <Line
              name="before"
              dataKey="before"
              stroke="var(--muted)"
              strokeWidth={2}
              dot={{ r: 4, fill: 'var(--muted)', stroke: 'var(--panel)', strokeWidth: 2 }}
              isAnimationActive={false}
              connectNulls={false}
            />
            <Line
              name="after"
              dataKey="after"
              stroke="var(--accent)"
              strokeWidth={2}
              dot={false}
              isAnimationActive={false}
              connectNulls
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
      <div className="inc-chart-legend inc-small">
        <span>
          <i className="inc-swatch inc-swatch-before" /> before (pre-action)
        </span>
        <span>
          <i className="inc-swatch inc-swatch-after" /> after
        </span>
      </div>
    </figure>
  )
}

export function VerificationView({ v, plan, action }: { v: Verification; plan?: Plan | null; action?: Action }) {
  const o = OUTCOME[v.outcome] ?? { icon: '•', label: v.outcome, cls: 'neutral' }
  const series = buildChartSeries(v, plan)
  return (
    <article className="inc-verif" data-testid={`verification-${v.id}`}>
      <div className="inc-plan-head">
        <strong>{v.id}</strong>
        <span className="inc-muted inc-small">
          for {v.action_id}
          {action && ` (${action.action_id})`}
        </span>
        <span className={`inc-chip inc-chip-${o.cls}`}>
          {o.icon} {o.label}
        </span>
        <span className="inc-muted inc-small">
          started <RelativeTime ts={v.started_at} />
        </span>
      </div>
      {v.outcome === 'pending' && (
        <div className="inc-window">
          <span className="inc-small">Stability window</span>
          <span className="inc-window-bar">
            <progress value={Math.min(v.elapsed_s ?? 0, v.window_s)} max={v.window_s} />
            <span className="inc-small">
              {Math.round(v.elapsed_s ?? 0)} / {v.window_s} s
            </span>
          </span>
        </div>
      )}
      {v.criteria.length > 0 && (
        <ul className="inc-claims">
          {v.criteria.map((c) => {
            const mark = c.passed === true ? '✓' : c.passed === false ? '✗' : '…'
            const cls = c.passed === true ? 'inc-claim-ok' : c.passed === false ? 'inc-claim-bad' : 'inc-claim-pending'
            return (
              <li key={c.label} className={`inc-claim ${cls}`}>
                <span className="inc-claim-mark">{mark}</span>
                <span className="inc-claim-text">{c.label}</span>
                <span className="inc-muted inc-small">
                  observed {fmtValue(c.observed)} / target {fmtValue(c.target)}
                </span>
              </li>
            )
          })}
        </ul>
      )}
      {series.length > 0 ? (
        <div className="inc-charts">
          {series.map((s) => (
            <SeriesChart key={s.key} series={s} />
          ))}
        </div>
      ) : (
        <p className="inc-muted">No samples yet.</p>
      )}
    </article>
  )
}

export function VerificationPanel({
  verifications,
  plans,
  actions,
}: {
  verifications: readonly Verification[]
  plans: readonly Plan[]
  actions: readonly Action[]
}) {
  if (verifications.length === 0) return null
  const actionById = new Map(actions.map((a) => [a.id, a]))
  const planById = new Map(plans.map((p) => [p.id, p]))
  return (
    <Card title="Verification">
      {verifications.map((v) => {
        const action = actionById.get(v.action_id)
        const plan = action?.plan_id ? planById.get(action.plan_id) : undefined
        return <VerificationView key={v.id} v={v} plan={plan} action={action} />
      })}
    </Card>
  )
}
