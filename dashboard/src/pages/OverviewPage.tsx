import { useState } from 'react'
import { Link } from 'react-router'
import type { ListResponse } from '../api/client'
import type {
  Approval,
  Graph,
  IncidentSummary,
  MetricsTick,
  Service,
  ServicesResponse,
} from '../api/types'
import { CostOptimizationCard } from '../components/CostOptimizationCard'
import { PredictionBanner } from '../components/PredictionBanner'
import { PriorityScore } from '../components/PriorityScore'
import { ServiceMap } from '../components/ServiceMap'
import { Skeleton } from '../components/Skeleton'
import {
  Bar,
  Card,
  Empty,
  ErrorBanner,
  RelativeTime,
  SeverityBadge,
  StateBadge,
  fmtDuration,
} from '../components/ui'
import { fmtNum, fmtPct, fmtUsd } from '../lib/format'
import { computeKpis } from '../lib/kpis'
import { useLiveEvents, useLiveQuery } from '../live/live'

const INCIDENT_EVENTS = ['incident.created', 'incident.updated'] as const

type KpiProps = { label: string; value: string; sub?: string; title?: string; tone?: string }

function Kpi({ label, value, sub, title, tone }: KpiProps) {
  return (
    <div className="kpi" title={title}>
      <div className="kpi-label">{label}</div>
      <div className={`kpi-value ${tone ?? ''}`}>{value}</div>
      {sub && <div className="kpi-sub">{sub}</div>}
    </div>
  )
}

function ServicesTable({ services }: { services: readonly Service[] }) {
  return (
    <div className="table-wrap">
      <table className="table">
        <thead>
          <tr>
            <th>Service</th>
            <th>Status</th>
            <th>Version</th>
            <th className="right">Replicas</th>
            <th className="right">RPS</th>
            <th className="right">p95</th>
            <th className="right">Errors</th>
            <th className="right">CPU</th>
            <th className="right">Memory</th>
            <th>Incident</th>
          </tr>
        </thead>
        <tbody>
          {services.map((s) => (
            <tr key={s.name}>
              <td>
                <strong>{s.name}</strong> <span className="muted small">{s.criticality}</span>
              </td>
              <td>
                <span className={`badge ${STATUS_TONE[s.status] ?? 'tone-muted'}`}>{s.status}</span>
              </td>
              <td className="mono">{s.version ?? '—'}</td>
              <td className="right num">{s.replicas ?? '—'}</td>
              <td className="right num">{fmtNum(s.metrics.rps)}</td>
              <td className="right num">{fmtNum(s.metrics.p95_ms, 0)} ms</td>
              <td className="right num">{fmtPct(s.metrics.error_rate, 1)}</td>
              <td className="right num">{fmtNum(s.metrics.cpu_pct)}%</td>
              <td className="right num">
                {fmtNum(s.metrics.mem_mb, 0)} MB <span className="muted">({fmtNum(s.metrics.mem_pct, 0)}%)</span>
              </td>
              <td>
                {s.open_incident_id ? (
                  <Link to={`/incidents/${s.open_incident_id}`}>{s.open_incident_id}</Link>
                ) : (
                  <span className="muted">—</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

const STATUS_TONE: Record<string, string> = {
  healthy: 'tone-ok',
  degraded: 'tone-warn',
  down: 'tone-bad',
  unknown: 'tone-muted',
}

function RecentIncidents({ incidents }: { incidents: readonly IncidentSummary[] }) {
  const recent = [...incidents].sort((a, b) => b.opened_at.localeCompare(a.opened_at)).slice(0, 7)
  if (recent.length === 0) return <Empty>No incidents yet. Everything is quiet.</Empty>
  return (
    <ul className="list-plain">
      {recent.map((i) => (
        <li key={i.id} style={{ padding: '8px 0', borderBottom: '1px solid var(--border)' }}>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <Link to={`/incidents/${i.id}`} className="mono">
              {i.id}
            </Link>
            <SeverityBadge severity={i.severity} />
            <StateBadge state={i.state} />
            <PriorityScore score={i.priority_score} breakdown={i.priority_breakdown} alignRight />
            <span className="muted small" style={{ marginLeft: 'auto' }}>
              <RelativeTime ts={i.opened_at} />
            </span>
          </div>
          <div className="small" style={{ marginTop: 4 }}>
            {i.title}
          </div>
          <div style={{ marginTop: 4 }}>
            <Bar value={i.confidence} label={i.confidence === null ? 'no RCA yet' : undefined} />
          </div>
        </li>
      ))}
    </ul>
  )
}

export default function OverviewPage() {
  const services = useLiveQuery<ServicesResponse>('/api/services')
  const graph = useLiveQuery<Graph>('/api/graph', { events: INCIDENT_EVENTS })
  const incidents = useLiveQuery<ListResponse<IncidentSummary>>('/api/incidents?sort=priority&limit=500', {
    events: INCIDENT_EVENTS,
  })
  const approvals = useLiveQuery<ListResponse<Approval>>('/api/approvals?limit=500', {
    events: ['approval.requested', 'incident.updated', 'action.executed'],
  })
  // metrics.tick (every 5 s) carries the full services list and graph edges: apply it directly.
  const [tick, setTick] = useState<MetricsTick | null>(null)
  useLiveEvents(['metrics.tick'], (msg) => setTick(msg.data as MetricsTick))

  const serviceList = tick?.services ?? services.data?.items
  const incidentList = incidents.data?.items ?? []
  const k = computeKpis(incidentList, serviceList ?? [], approvals.data?.items ?? [])
  const loadingKpis = serviceList === undefined || incidents.data === undefined
  const v = (s: string) => (loadingKpis ? '…' : s)

  return (
    <>
      <div className="page-head">
        <h1>Overview</h1>
        <span className="muted">Detect · Understand · Heal · Verify · Learn</span>
      </div>
      <ErrorBanner error={services.error ?? incidents.error} />
      <PredictionBanner incidents={incidentList} />

      <div className="kpis">
        <Kpi
          label="Services healthy"
          value={v(`${k.servicesHealthy}/${k.servicesTotal}`)}
          tone={k.servicesHealthy < k.servicesTotal ? 'warn' : 'ok'}
          sub={k.unhealthy.length ? k.unhealthy.join(', ') : 'all healthy'}
        />
        <Kpi
          label="Open incidents"
          value={v(String(k.openIncidents))}
          tone={k.openIncidents > 0 ? 'bad' : 'ok'}
          sub={`${k.escalated} escalated`}
        />
        <Kpi
          label="MTTD"
          value={v(fmtDuration(k.mttdS))}
          sub={`mean of ${k.mttdN} incidents`}
          title="Mean time to detect, over the loaded incidents (approximation: last 500)"
        />
        <Kpi
          label="MTTR"
          value={v(fmtDuration(k.mttrS))}
          sub={`mean of ${k.mttrN} resolved`}
          title="Mean time to resolve, over the loaded incidents (approximation: last 500)"
        />
        <Kpi
          label="Auto-resolved"
          value={v(fmtPct(k.autoResolvedRate))}
          sub={`approx. · ${k.closedN} closed`}
          title="Approximation: RESOLVED incidents with no approved human approval ÷ closed incidents (resolved, escalated, failed)"
        />
        <Kpi
          label="AI cost today"
          value={v(fmtUsd(k.costToday))}
          sub={`${k.tokensToday.toLocaleString()} tokens · UTC day`}
          title="Sum of llm_cost_usd of incidents opened today (UTC)"
        />
      </div>

      <div className="grid grid-main">
        <Card
          title="Service health map"
          className="flush"
          actions={
            <span className="legend">
              <span>
                <span className="dot ok" /> healthy
              </span>
              <span>
                <span className="dot warn" /> degraded
              </span>
              <span>
                <span className="dot bad" /> down / blast radius
              </span>
              <span>edge width = rps · dashed = declared only</span>
            </span>
          }
        >
          {graph.data ? (
            <ServiceMap graph={graph.data} services={serviceList} edges={tick?.graph?.edges} />
          ) : (
            <div className="flow" style={{ padding: 16 }}>
              {graph.error ? <ErrorBanner error={graph.error} /> : <Skeleton rows={8} />}
            </div>
          )}
        </Card>
        <Card
          title="Recent incidents"
          actions={
            <Link to="/incidents" className="small">
              All incidents
            </Link>
          }
        >
          {incidents.data ? <RecentIncidents incidents={incidentList} /> : <Skeleton rows={8} />}
        </Card>
      </div>

      <CostOptimizationCard />

      <Card title="Services" className="flush">
        {serviceList ? <ServicesTable services={serviceList} /> : <Skeleton rows={4} />}
      </Card>
    </>
  )
}
