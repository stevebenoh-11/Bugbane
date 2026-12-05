// Incident detail — "the money screen" (docs/BUILD_PLAN.md Phase 7 item 3).
// Data: GET /api/incidents/{id}, refetched on incident.updated / approval.requested / action.executed /
// verification.update for this incident; pending verifications are overlaid live from
// verification.update; the agent trace is its own live query (AgentTrace).
import { useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router'
import { useAuth } from '../../auth/auth'
import { ErrorBanner, Spinner } from '../../components/ui'
import { useLiveEvents, useLiveQuery } from '../../live/live'
import { Actions } from './Actions'
import { AgentTrace } from './AgentTrace'
import { Approvals } from './Approvals'
import { AskSentinel } from './AskSentinel'
import { EvidenceList } from './EvidenceList'
import { Hypotheses } from './Hypotheses'
import { IncidentHeader } from './IncidentHeader'
import { DETAIL_EVENTS, actionIdSet, detailEventMatches, mergeVerifications } from './logic'
import { Plans } from './Plans'
import { PredictionPanel } from './Prediction'
import { CostCard, FeedbackCard, KbCallout } from './SidePanels'
import { Timeline } from './Timeline'
import type { IncidentDetail, Verification } from './types'
import { VerificationPanel } from './Verification'
import './incident.css'

export default function IncidentDetailPage() {
  const { id = '' } = useParams()
  if (!id) return <ErrorBanner error={new Error('No incident id in the URL')} />
  // keyed: navigating to another incident (e.g. the KB "seen before" link) resets all live state
  return <IncidentDetailView key={id} id={id} />
}

function IncidentDetailView({ id }: { id: string }) {
  const { can } = useAuth()
  const canOperate = can('operator')

  // The filters run on live messages (outside render); they read the latest action ids via a ref.
  const actionIds = useRef<Set<string>>(new Set())
  const q = useLiveQuery<IncidentDetail>(`/api/incidents/${encodeURIComponent(id)}`, {
    events: DETAIL_EVENTS,
    filter: (m) => detailEventMatches(m, id, actionIds.current),
  })
  const incident = q.data
  useEffect(() => {
    actionIds.current = actionIdSet(incident)
  }, [incident])

  const [liveVer, setLiveVer] = useState<Record<string, Verification>>({})
  useLiveEvents(['verification.update'], (m) => {
    if (!detailEventMatches(m, id, actionIds.current)) return
    const v = m.data as Verification
    if (v && typeof v.id === 'string') setLiveVer((prev) => ({ ...prev, [v.id]: v }))
  })

  if (q.loading && !incident) return <Spinner />
  if (!incident)
    return (
      <div className="inc-page">
        <Link to="/incidents" className="inc-back">
          ← Incidents
        </Link>
        {q.error ? <ErrorBanner error={q.error} /> : <p className="inc-muted">Incident {id} not found.</p>}
      </div>
    )

  const verifications = mergeVerifications(incident.verifications ?? [], liveVer)

  return (
    <div className="inc-page" data-testid="incident-detail">
      <Link to="/incidents" className="inc-back">
        ← Incidents
      </Link>
      {q.error && <ErrorBanner error={q.error} />}
      <IncidentHeader incident={incident} />
      {incident.prediction && <PredictionPanel prediction={incident.prediction} />}
      {incident.kb_match && <KbCallout match={incident.kb_match} />}
      <div className="inc-grid">
        <div className="inc-main">
          <Timeline entries={incident.timeline ?? []} state={incident.state} />
          <Approvals
            approvals={incident.approvals ?? []}
            incidentId={incident.id}
            canOperate={canOperate}
            onDecided={q.reload}
          />
          <Hypotheses
            hypotheses={incident.hypotheses ?? []}
            rcaStatus={incident.rca_status}
            missing={incident.missing_information}
            candidates={incident.root_candidates}
          />
          <AskSentinel incidentId={incident.id} />
          <Plans plans={incident.plans ?? []} />
          <Actions actions={incident.actions ?? []} canOperate={canOperate} onChanged={q.reload} />
          <VerificationPanel
            verifications={verifications}
            plans={incident.plans ?? []}
            actions={incident.actions ?? []}
          />
          <EvidenceList items={incident.evidence ?? []} />
        </div>
        <aside className="inc-side">
          <AgentTrace incidentId={incident.id} />
          <CostCard incident={incident} />
          <FeedbackCard
            incidentId={incident.id}
            feedback={incident.feedback}
            canOperate={canOperate}
            onSaved={q.reload}
          />
        </aside>
      </div>
    </div>
  )
}
