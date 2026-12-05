// Overview cost card (BUILD_PLAN 8.12, Phase 9 item 3): AI spend today against the daily budget,
// what model routing and prompt caching saved, which model runs which task, and the infrastructure
// "Potential savings" (scale-in recommendations for idle replicas; recommendation only).
import { Link } from 'react-router'
import type { CostSummary } from '../api/insights'
import { fmtDuration, fmtUsd } from '../lib/format'
import { useLiveQuery } from '../live/live'
import { Card, ErrorBanner } from './ui'
import { Skeleton } from './Skeleton'
import './insights.css'

const EVENTS = ['incident.created', 'incident.updated'] as const

function tokens(n: number): string {
  return n >= 10_000 ? `${(n / 1000).toFixed(0)}k` : n.toLocaleString()
}

function meterColor(ratio: number): string {
  return ratio >= 0.9 ? 'var(--bad)' : ratio >= 0.6 ? 'var(--warn)' : 'var(--ok)'
}

export function CostOptimizationView({ data }: { data: CostSummary }) {
  const { llm, infra } = data
  const today = llm.today
  const budget = llm.budget
  const ratio = Math.min(1, Math.max(0, budget.used_ratio))
  const saved = today.savings.routing_usd + Math.max(0, today.savings.prompt_cache_usd)
  return (
    <div data-testid="cost-card">
      <div className="cost-grid">
        <section>
          <h3>AI spend today</h3>
          <div className="cost-big">{fmtUsd(today.cost_usd)}</div>
          <div className="muted small">
            {today.calls} LLM calls · {tokens(today.input_tokens + today.output_tokens)} tokens
            {today.failed_calls > 0 && ` · ${today.failed_calls} failed`}
          </div>
          <div
            className="cost-meter"
            role="meter"
            aria-label="Daily LLM budget used"
            aria-valuemin={0}
            aria-valuemax={1}
            aria-valuenow={ratio}
          >
            <span style={{ width: `${ratio * 100}%`, background: meterColor(ratio) }} />
          </div>
          <div className="muted small">
            {fmtUsd(budget.spent_usd)} of {fmtUsd(budget.daily_usd)} daily budget
            {budget.over_budget ? ' · over budget: deterministic fallback' : ` · ${fmtUsd(budget.remaining_usd)} left`}
          </div>
          <ul className="cost-list">
            <li>
              <span>Avg per incident</span>
              <span>{fmtUsd(llm.all_time?.cost_per_incident_usd)}</span>
            </li>
            <li>
              <span>Deterministic RCAs today</span>
              <span>{llm.all_time?.deterministic_rcas_today ?? 0} · $0</span>
            </li>
            {llm.top_incidents.slice(0, 2).map((i) => (
              <li key={i.incident_id} title={i.title ?? undefined}>
                <Link to={`/incidents/${i.incident_id}`}>{i.incident_id}</Link>
                <span>{fmtUsd(i.cost_usd)}</span>
              </li>
            ))}
          </ul>
        </section>

        <section>
          <h3>Model routing &amp; savings</h3>
          <div className="cost-big">{fmtUsd(saved)}</div>
          <div className="muted small">saved today vs. list price on the RCA model</div>
          <ul className="cost-list">
            <li>
              <span>Routing (fast model)</span>
              <span>{fmtUsd(today.savings.routing_usd)}</span>
            </li>
            <li>
              <span>Prompt caching</span>
              <span>{fmtUsd(today.savings.prompt_cache_usd)}</span>
            </li>
            {llm.routing.tasks.map((t) => (
              <li key={t.task}>
                <span>
                  {t.task} <span className="muted">({t.tier})</span>
                </span>
                <span className="mono small">{t.model}</span>
              </li>
            ))}
          </ul>
        </section>

        <section>
          <h3>Potential savings</h3>
          <div className="cost-big">
            {fmtUsd(infra.potential_savings_usd_month)}
            <span className="muted small"> / month</span>
          </div>
          {infra.recommendations.length === 0 ? (
            <div className="muted small">
              No idle replicas among {infra.services_checked} services (rule: &gt; 1 replica, CPU &lt;{' '}
              {infra.idle_rule.cpu_pct_below}% and memory &lt; {infra.idle_rule.mem_pct_below}% for{' '}
              {fmtDuration(infra.idle_rule.window_s)}).
            </div>
          ) : (
            <ul className="cost-list">
              {infra.recommendations.map((r) => (
                <li key={r.service} title={r.reason}>
                  <span>
                    <span className="badge tone-accent">{r.action_id}</span> {r.service} {r.replicas}→
                    {r.replicas_after}
                  </span>
                  <span>{fmtUsd(r.est_savings_usd_month)}/mo</span>
                </li>
              ))}
            </ul>
          )}
          <div className="cost-note">
            Recommendation only: nothing is executed. Rates ${infra.rates.vcpu_hour_usd}/vCPU-h, $
            {infra.rates.gb_hour_usd}/GB-h.
          </div>
        </section>
      </div>
    </div>
  )
}

export function CostOptimizationCard() {
  const q = useLiveQuery<CostSummary>('/api/cost', { events: EVENTS })
  return (
    <Card title="Cost optimization">
      {q.data ? (
        <CostOptimizationView data={q.data} />
      ) : q.error ? (
        <ErrorBanner error={q.error} />
      ) : (
        <Skeleton rows={4} />
      )}
    </Card>
  )
}
