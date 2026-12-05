// Predicted exhaustion behind the incident (Phase 9 item 1): a live countdown while the prediction
// is open ("Predicted memory exhaustion in 3m 40s"), then how it ended (averted by a pre-emptive
// action, limit reached, or cleared).
import { fmtAbsolute } from '../../lib/format'
import { predictionView } from '../../lib/prediction'
import { useNow } from '../../lib/useNow'
import type { Prediction } from './types'
import '../../components/insights.css'

export function PredictionPanel({ prediction }: { prediction: Prediction }) {
  const now = useNow(1000)
  const view = predictionView(prediction, now)
  const limit = typeof prediction.limit === 'number' ? ` · limit ${Math.round(prediction.limit)} MB` : ''
  return (
    <div
      className={`pred-panel pred-panel-${view.tone}`}
      role="status"
      data-testid="prediction-panel"
      data-status={prediction.status}
    >
      <div className="pred-headline">
        <span aria-hidden="true">{view.icon}</span> {view.headline}
      </div>
      <div className="pred-detail">{view.detail}</div>
      <div className="pred-detail">
        {prediction.anomaly_id} · expected at {fmtAbsolute(prediction.exhausts_at)}
        {limit}
      </div>
    </div>
  )
}
