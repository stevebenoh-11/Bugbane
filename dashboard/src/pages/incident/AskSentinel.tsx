// "Ask Sentinel" (Phase 9 item 4): read-only questions about this incident, answered from its
// evidence only (POST /api/incidents/{id}/ask). Citations link to the evidence list; a deterministic
// answer (LLM unavailable) is flagged. Every string is a React text node (no innerHTML).
import { type FormEvent, useState } from 'react'
import { ApiError, api } from '../../api/client'
import type { AskCitation, AskResponse } from '../../api/insights'
import { Card } from '../../components/ui'
import { fmtUsd } from '../../lib/format'
import '../../components/insights.css'

const QUESTION_MAX = 500
const SUGGESTIONS = [
  'Why did this happen?',
  'What evidence supports the root cause?',
  'What did Sentinel do, and did it work?',
] as const
const EV_REF = /(EV-\d{4,})/g

interface Turn {
  n: number
  question: string
  answer?: AskResponse
  error?: string
}

/** Answer text with every cited `EV-xxxx` rendered as a link to its evidence item. */
function AnswerText({ text, citations }: { text: string; citations: readonly AskCitation[] }) {
  const known = new Map(citations.map((c) => [c.id, c]))
  const parts = text.split(EV_REF)
  return (
    <div className="ask-a">
      {parts.map((part, i) => {
        const c = known.get(part)
        if (!c) return <span key={i}>{part}</span>
        return (
          <a key={i} href={`#ev-${c.id}`} className="inc-chip ask-cite" title={c.summary}>
            {c.id}
          </a>
        )
      })}
    </div>
  )
}

function AnswerMeta({ a }: { a: AskResponse }) {
  return (
    <div className="ask-meta">
      {a.degraded ? (
        <span className="inc-chip inc-chip-warn" title={`LLM unavailable: ${a.reason ?? 'unknown'}`}>
          deterministic answer ({a.reason ?? 'LLM unavailable'})
        </span>
      ) : (
        <span className="inc-chip" title={`${a.tokens.toLocaleString()} tokens`}>
          {a.model ?? 'LLM'} · {fmtUsd(a.cost_usd)}
        </span>
      )}
      {!a.grounded && <span className="inc-chip inc-chip-bad">no evidence cited</span>}
      {a.citations.map((c) => (
        <a key={c.id} href={`#ev-${c.id}`} className="inc-chip ask-cite" title={c.summary}>
          {c.id} · {c.kind}
        </a>
      ))}
    </div>
  )
}

export function AskSentinel({ incidentId }: { incidentId: string }) {
  const [question, setQuestion] = useState('')
  const [busy, setBusy] = useState(false)
  const [turns, setTurns] = useState<Turn[]>([])

  const ask = async (raw: string) => {
    const q = raw.trim()
    if (q.length < 3 || busy) return
    const n = turns.length + 1
    setBusy(true)
    setTurns((prev) => [{ n, question: q }, ...prev])
    setQuestion('')
    let update: Partial<Turn>
    try {
      const answer = await api<AskResponse>(`/api/incidents/${encodeURIComponent(incidentId)}/ask`, {
        method: 'POST',
        body: { question: q },
      })
      update = { answer }
    } catch (e) {
      update = { error: e instanceof ApiError ? e.message : String(e) }
    } finally {
      setBusy(false)
    }
    setTurns((prev) => prev.map((t) => (t.n === n ? { ...t, ...update } : t)))
  }

  const onSubmit = (e: FormEvent) => {
    e.preventDefault()
    void ask(question)
  }

  return (
    <Card title="Ask Sentinel">
      <div data-testid="ask-sentinel">
        <form className="ask-form" onSubmit={onSubmit} aria-label="Ask Sentinel">
          <input
            aria-label="Question about this incident"
            placeholder="Ask about this incident…"
            value={question}
            maxLength={QUESTION_MAX}
            onChange={(e) => setQuestion(e.target.value)}
            disabled={busy}
          />
          <button type="submit" className="inc-btn" disabled={busy || question.trim().length < 3}>
            {busy ? '…' : 'Ask'}
          </button>
        </form>
        <div className="ask-suggest">
          {SUGGESTIONS.map((s) => (
            <button key={s} type="button" className="inc-chip inc-chip-btn" onClick={() => void ask(s)} disabled={busy}>
              {s}
            </button>
          ))}
        </div>
        <p className="inc-small inc-muted">Read-only: answers cite this incident's evidence and never take action.</p>
        {turns.length > 0 && (
          <ol className="ask-turns" aria-label="Answers">
            {turns.map((t) => (
              <li key={t.n}>
                <div className="ask-q">Q: {t.question}</div>
                {t.answer ? (
                  <>
                    <AnswerText text={t.answer.answer} citations={t.answer.citations} />
                    <AnswerMeta a={t.answer} />
                  </>
                ) : t.error ? (
                  <p className="inc-error" role="alert">
                    {t.error}
                  </p>
                ) : (
                  <p className="inc-muted inc-small">Thinking…</p>
                )}
              </li>
            ))}
          </ol>
        )}
      </div>
    </Card>
  )
}
