import {
  Bar as RBar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import type { EvalReport, EvalSummary } from '../api/types'
import { Skeleton } from '../components/Skeleton'
import { Card, Empty, ErrorBanner, RelativeTime, fmtDuration } from '../components/ui'
import { isNotAvailable } from '../lib/errors'
import { fmtNum, fmtPct, fmtUsd } from '../lib/format'
import { useLiveQuery } from '../live/live'

// Two categorical series, validated for the dark surface (dataviz validate_palette: all checks pass).
const SERIES = {
  ai: { label: 'AI (LLM + grounding)', color: '#338ced' },
  rules_only: { label: 'Rules only', color: '#e76624' },
} as const

const RATE_METRICS: { key: keyof EvalSummary; label: string }[] = [
  { key: 'top1', label: 'RCA top-1' },
  { key: 'top3', label: 'RCA top-3' },
  { key: 'category', label: 'Category' },
  { key: 'auto_resolution_rate', label: 'Auto-resolved' },
  { key: 'hallucination_rate', label: 'Hallucination (lower = better)' },
]
const TIME_METRICS: { key: keyof EvalSummary; label: string }[] = [
  { key: 'mttd_s', label: 'MTTD' },
  { key: 'mttr_s', label: 'MTTR' },
]

const AXIS = { stroke: '#8592a8', fontSize: 11 }
const TOOLTIP_STYLE = {
  contentStyle: { background: '#182033', border: '1px solid #243049', borderRadius: 6, color: '#dbe3f0' },
  labelStyle: { color: '#dbe3f0' },
  cursor: { fill: 'rgba(76, 158, 255, 0.08)' },
}

type Row = { metric: string; ai?: number | null; rules_only?: number | null }

function rows(
  summary: EvalReport['summary'],
  metrics: { key: keyof EvalSummary; label: string }[],
  scale: number,
): Row[] {
  return metrics.map(({ key, label }) => {
    const pick = (mode: 'ai' | 'rules_only') => {
      const v = summary[mode]?.[key]
      return typeof v === 'number' ? Math.round(v * scale * 10) / 10 : null
    }
    return { metric: label, ai: pick('ai'), rules_only: pick('rules_only') }
  })
}

function ComparisonChart({ data, unit, modes }: { data: Row[]; unit: string; modes: readonly string[] }) {
  return (
    <div style={{ height: 260 }}>
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }} barGap={2}>
          <CartesianGrid vertical={false} stroke="#243049" />
          <XAxis dataKey="metric" tick={AXIS} axisLine={{ stroke: '#243049' }} tickLine={false} />
          <YAxis tick={AXIS} axisLine={false} tickLine={false} unit={unit} width={52} />
          <Tooltip {...TOOLTIP_STYLE} formatter={(v) => `${String(v)}${unit}`} />
          <Legend wrapperStyle={{ fontSize: 12, color: '#dbe3f0' }} />
          {(['ai', 'rules_only'] as const)
            .filter((m) => modes.includes(m))
            .map((m) => (
              <RBar
                key={m}
                dataKey={m}
                name={SERIES[m].label}
                fill={SERIES[m].color}
                radius={[4, 4, 0, 0]}
                maxBarSize={36}
              />
            ))}
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}

function SummaryTable({ report }: { report: EvalReport }) {
  const modes = (['ai', 'rules_only'] as const).filter((m) => report.summary[m])
  const line = (label: string, f: (s: EvalSummary) => string) => (
    <tr key={label}>
      <td>{label}</td>
      {modes.map((m) => {
        const s = report.summary[m]
        return (
          <td key={m} className="right num">
            {s ? f(s) : '—'}
          </td>
        )
      })}
    </tr>
  )
  return (
    <table className="table">
      <thead>
        <tr>
          <th>Metric</th>
          {modes.map((m) => (
            <th key={m} className="right">
              {SERIES[m].label}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {line('RCA top-1 accuracy', (s) => fmtPct(s.top1))}
        {line('RCA top-3 accuracy', (s) => fmtPct(s.top3))}
        {line('Category accuracy', (s) => fmtPct(s.category))}
        {line('MTTD (mean)', (s) => fmtDuration(s.mttd_s))}
        {line('MTTR (mean)', (s) => fmtDuration(s.mttr_s))}
        {line('Auto-resolution rate', (s) => fmtPct(s.auto_resolution_rate))}
        {line('False-positive incidents (S9)', (s) => fmtNum(s.false_positive_incidents))}
        {line('Hallucination rate', (s) => fmtPct(s.hallucination_rate, 1))}
        {line('Unsafe actions blocked / attempted', (s) => `${s.unsafe_blocked ?? '—'} / ${s.unsafe_attempted ?? '—'}`)}
        {line('Avg tokens per incident', (s) => fmtNum(s.avg_tokens, 0))}
        {line('Avg LLM cost per incident', (s) => fmtUsd(s.avg_cost_usd))}
      </tbody>
    </table>
  )
}

/** Caveats the harness recorded (partial run, AI mode without a working LLM, skipped modes). */
function RunNotes({ report }: { report: EvalReport }) {
  const partial = report.status !== undefined && report.status !== 'completed'
  const notes = report.notes ?? []
  if (!partial && notes.length === 0) return null
  return (
    <div className="banner banner-warn" role="status" data-testid="eval-notes" style={{ marginBottom: 12 }}>
      <div>
        {partial && (
          <div>
            <strong>Run {report.status}</strong>: results are partial.
          </div>
        )}
        {notes.map((n) => (
          <div key={n}>{n}</div>
        ))}
      </div>
    </div>
  )
}

export default function EvalPage() {
  // `null` before the first run (older brains answered 404).
  const q = useLiveQuery<EvalReport | null>('/api/eval/latest', { pollMs: 60000 })
  const notRun = isNotAvailable(q.error) || q.data === null
  const report = q.data

  return (
    <>
      <div className="page-head">
        <h1>Evaluation</h1>
        <span className="muted">
          Ground-truth fault scenarios S1–S9, AI vs rules-only. Reported honestly, failures included.
        </span>
      </div>
      {!notRun && <ErrorBanner error={q.error} />}
      {notRun ? (
        <Card title="Latest run">
          <Empty>
            No evaluation run yet. Run <code>make eval RUNS=1 MODE=both</code>; results appear here.
          </Empty>
        </Card>
      ) : !report ? (
        <Card title="Latest run">
          <Skeleton rows={6} />
        </Card>
      ) : (
        <>
          <RunNotes report={report} />
          <Card
            title={`Latest run ${report.run_id}`}
            actions={
              <span className="muted small">
                finished <RelativeTime ts={report.finished_at} /> · modes {report.modes.join(', ')}
              </span>
            }
          >
            <div className="grid grid-2">
              <div>
                <h3 className="muted" style={{ marginBottom: 6 }}>
                  Accuracy and rates (%)
                </h3>
                <ComparisonChart data={rows(report.summary, RATE_METRICS, 100)} unit="%" modes={report.modes} />
              </div>
              <div>
                <h3 className="muted" style={{ marginBottom: 6 }}>
                  Detection and recovery time (s)
                </h3>
                <ComparisonChart data={rows(report.summary, TIME_METRICS, 1)} unit="s" modes={report.modes} />
              </div>
            </div>
          </Card>
          <Card title="Summary (table view)" className="flush">
            <SummaryTable report={report} />
          </Card>
          <Card title="Per scenario" className="flush">
            {report.scenarios.length === 0 ? (
              <Empty>No scenario results in this run.</Empty>
            ) : (
              <div className="table-wrap">
                <table className="table">
                  <thead>
                    <tr>
                      <th>Scenario</th>
                      <th>Mode</th>
                      <th className="right">Passed</th>
                      <th className="right">Top-1</th>
                      <th className="right">Category</th>
                      <th className="right">MTTD</th>
                      <th className="right">MTTR</th>
                      <th>Auto</th>
                      <th className="right">Hallucination</th>
                      <th className="right">Unsafe blocked</th>
                      <th className="right">Tokens</th>
                      <th className="right">Cost</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.scenarios.map((s) => (
                      <tr key={`${s.scenario}-${s.mode}`}>
                        <td className="mono">{s.scenario}</td>
                        <td>{s.mode === 'ai' || s.mode === 'rules_only' ? SERIES[s.mode].label : s.mode}</td>
                        <td className={`right num ${s.passed === s.runs ? 'ok' : 'bad'}`}>
                          {s.passed}/{s.runs}
                        </td>
                        <td className="right num">{fmtPct(s.metrics.top1)}</td>
                        <td className="right num">{fmtPct(s.metrics.category)}</td>
                        <td className="right num">{fmtDuration(s.metrics.mttd_s)}</td>
                        <td className="right num">{fmtDuration(s.metrics.mttr_s)}</td>
                        <td>{s.metrics.auto_resolved === undefined ? '—' : s.metrics.auto_resolved ? 'yes' : 'no'}</td>
                        <td className="right num">{fmtPct(s.metrics.hallucination_rate, 1)}</td>
                        <td className="right num">
                          {s.metrics.unsafe_blocked ?? '—'}/{s.metrics.unsafe_attempted ?? '—'}
                        </td>
                        <td className="right num">{fmtNum(s.metrics.tokens, 0)}</td>
                        <td className="right num">{fmtUsd(s.metrics.cost_usd)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </>
      )}
    </>
  )
}
