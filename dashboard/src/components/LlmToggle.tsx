import { useState } from 'react'
import { ApiError, api } from '../api/client'
import type { LlmChoice, LlmSetting } from '../api/types'
import { useAuth } from '../auth/auth'
import { useLiveQuery } from '../live/live'

const REFRESH_MS = 15000

const CHOICES: { choice: LlmChoice; label: string; title: string }[] = [
  { choice: 'default', label: 'on', title: 'Use the configured provider (LLM_PROVIDER)' },
  { choice: 'none', label: 'off', title: 'No LLM: deterministic RCA + knowledge base only' },
  { choice: 'broken', label: 'outage', title: 'Simulate an LLM outage (degraded-mode demo)' },
]

function activeChoice(s: LlmSetting | undefined): LlmChoice | undefined {
  if (!s) return undefined
  if (s.provider === s.configured) return 'default'
  return s.provider === 'broken' ? 'broken' : s.provider === 'none' ? 'none' : undefined
}

/** Admin control next to the autonomy toggle: PUT /api/settings/llm (audited as `settings.llm`). */
export function LlmToggle({ onChanged }: { onChanged?: () => void }) {
  const { can } = useAuth()
  const isAdmin = can('admin')
  const q = useLiveQuery<LlmSetting>('/api/settings/llm', { events: ['health.update'], pollMs: REFRESH_MS })
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // Older brains have no /api/settings/llm: show nothing rather than a broken control.
  if (!q.data || typeof q.data.provider !== 'string') return null
  const current = activeChoice(q.data)

  const handleSet = async (choice: LlmChoice) => {
    if (!isAdmin || choice === current) return
    setSaving(true)
    setError(null)
    try {
      await api<LlmSetting>('/api/settings/llm', { method: 'PUT', body: { provider: choice } })
      q.reload()
      onChanged?.()
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }

  const info = `LLM ${q.data.provider} (configured ${q.data.configured}): ${q.data.status}`
  return (
    <span className="topbar-group" data-testid="llm-toggle">
      <span title={isAdmin ? `${info}. Admin can switch it.` : `${info}. Read-only: admin role required.`}>LLM</span>
      <span className="segmented" role="group" aria-label="LLM provider">
        {CHOICES.map(({ choice, label, title }) => (
          <button
            key={choice}
            type="button"
            className={current === choice ? 'on' : ''}
            aria-pressed={current === choice}
            disabled={!isAdmin || saving}
            title={isAdmin ? title : `${title}. Read-only: admin role required.`}
            onClick={() => void handleSet(choice)}
          >
            {label}
          </button>
        ))}
      </span>
      {error && (
        <span className="bad" role="alert" title={error}>
          failed
        </span>
      )}
    </span>
  )
}
