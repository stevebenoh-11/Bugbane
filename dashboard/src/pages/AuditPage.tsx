import { useState } from 'react'
import { api, type ListResponse } from '../api/client'
import type { AuditEntry, AuditVerify } from '../api/types'
import { Skeleton } from '../components/Skeleton'
import { Card, Empty, ErrorBanner, RelativeTime, Spinner } from '../components/ui'
import { isNotAvailable } from '../lib/errors'
import { useLiveQuery } from '../live/live'

const PAGE = 100
const EXPORT_PAGE = 500
// Nearly every pipeline step appends to the audit log; these events mean "new entries".
const EVENTS = [
  'anomaly.new',
  'incident.created',
  'incident.updated',
  'approval.requested',
  'action.executed',
  'security.quarantine',
] as const

function short(hash: string): string {
  return hash.length > 12 ? `${hash.slice(0, 10)}…` : hash
}

async function exportAll(): Promise<void> {
  const all: AuditEntry[] = []
  for (;;) {
    const after = all.length ? (all[all.length - 1]?.seq ?? 0) : 0
    const page = await api<ListResponse<AuditEntry>>(`/api/audit?limit=${EXPORT_PAGE}&after_seq=${after}`)
    all.push(...page.items)
    if (page.items.length === 0 || all.length >= page.total) break
  }
  const blob = new Blob([JSON.stringify(all, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `sentinel-audit-${new Date().toISOString().slice(0, 19).replaceAll(':', '')}.json`
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

function IntegrityCard() {
  const v = useLiveQuery<AuditVerify>('/api/audit/verify', { events: ['action.executed'], pollMs: 30000 })
  const d = v.data
  const status = !d ? (
    v.error ? (
      <span className="bad">verification unavailable</span>
    ) : (
      <Spinner />
    )
  ) : d.intact ? (
    <span className="ok" data-testid="audit-intact">
      ✓ Audit chain intact ({d.entries.toLocaleString()} entries)
    </span>
  ) : (
    <span className="bad" data-testid="audit-broken">
      ✗ Audit chain BROKEN at seq {d.first_bad_seq ?? '?'} ({d.entries.toLocaleString()} entries)
    </span>
  )
  return (
    <Card
      title="Integrity"
      actions={
        <button type="button" className="btn btn-sm" onClick={v.reload}>
          Re-verify
        </button>
      }
    >
      <div style={{ display: 'flex', gap: 16, alignItems: 'baseline', flexWrap: 'wrap' }}>
        <strong style={{ fontSize: 16 }}>{status}</strong>
        {d && (
          <span className="muted small">
            checked <RelativeTime ts={d.checked_at} /> · hash = sha256(prev_hash + canonical_json(entry))
          </span>
        )}
      </div>
    </Card>
  )
}

export default function AuditPage() {
  const head = useLiveQuery<ListResponse<AuditEntry>>('/api/audit?limit=1', { events: EVENTS })
  const total = head.data?.total
  const [back, setBack] = useState(0) // entries skipped from the newest end
  const [exporting, setExporting] = useState(false)
  const [exportError, setExportError] = useState<Error | undefined>(undefined)

  const after = total === undefined ? null : Math.max(0, total - PAGE - back)
  const limit = total === undefined ? PAGE : Math.min(PAGE, Math.max(1, total - back))
  const win = useLiveQuery<ListResponse<AuditEntry>>(
    after === null ? null : `/api/audit?limit=${limit}&after_seq=${after}`,
  )
  // Keep showing the previous window while the next one loads (no flicker when new entries arrive).
  const [lastItems, setLastItems] = useState<AuditEntry[]>([])
  if (win.data && win.data.items !== lastItems) setLastItems(win.data.items)
  const rows = [...(win.data?.items ?? lastItems)].reverse()

  const handleExport = async () => {
    setExporting(true)
    setExportError(undefined)
    try {
      await exportAll()
    } catch (e) {
      setExportError(e instanceof Error ? e : new Error(String(e)))
    } finally {
      setExporting(false)
    }
  }

  const notBuilt = isNotAvailable(head.error)
  const hasOlder = total !== undefined && total - back - PAGE > 0
  const first = rows.at(-1)?.seq
  const lastSeq = rows[0]?.seq

  return (
    <>
      <div className="page-head">
        <h1>Audit log</h1>
        <span className="muted">Tamper-evident, hash-chained record of every detection, decision and action.</span>
      </div>
      <IntegrityCard />
      {!notBuilt && <ErrorBanner error={head.error ?? win.error ?? exportError} />}
      <Card
        title={total === undefined ? 'Entries' : `Entries (${total.toLocaleString()})`}
        className="flush"
        actions={
          <>
            {first !== undefined && (
              <span className="muted small">
                seq {first}–{lastSeq}
              </span>
            )}
            <button type="button" className="btn btn-sm" disabled={back === 0} onClick={() => setBack(0)}>
              Newest
            </button>
            <button
              type="button"
              className="btn btn-sm"
              disabled={!hasOlder}
              onClick={() => setBack((b) => b + PAGE)}
            >
              Older
            </button>
            <button type="button" className="btn btn-sm" disabled={exporting} onClick={() => void handleExport()}>
              {exporting ? 'Exporting…' : 'Export JSON'}
            </button>
          </>
        }
      >
        {notBuilt ? (
          <Empty>The audit API is not available on this brain yet.</Empty>
        ) : !win.data && rows.length === 0 ? (
          total === 0 ? (
            <Empty>No audit entries yet.</Empty>
          ) : (
            <div className="card-body">
              <Skeleton rows={8} />
            </div>
          )
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th className="right">Seq</th>
                  <th>When</th>
                  <th>Actor</th>
                  <th>Event</th>
                  <th>Payload</th>
                  <th>Hash</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((e) => (
                  <tr key={e.seq}>
                    <td className="right num mono">{e.seq}</td>
                    <td>
                      <RelativeTime ts={e.ts} />
                    </td>
                    <td className="mono">{e.actor}</td>
                    <td className="mono">{e.event}</td>
                    <td className="wrap">
                      <code className="muted">{JSON.stringify(e.payload)}</code>
                    </td>
                    <td className="mono muted" title={`hash ${e.hash}\nprev ${e.prev_hash}`}>
                      {short(e.hash)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </>
  )
}
