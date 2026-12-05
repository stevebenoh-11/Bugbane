import { ApiError } from '../api/client'

// docs/API.md `POST /api/approvals/{id}`: reason required, 5–500 characters.
export const REASON_MIN = 5
export const REASON_MAX = 500

export type Decision = 'approve' | 'reject'

/** null when valid, otherwise the message to show under the reason field. */
export function validateReason(reason: string): string | null {
  const len = reason.trim().length
  if (len === 0) return 'A reason is required: say why you approve or reject.'
  if (len < REASON_MIN) return `Reason must be at least ${REASON_MIN} characters.`
  if (len > REASON_MAX) return `Reason must be at most ${REASON_MAX} characters.`
  return null
}

export function isExpired(expiresAt: string, now: number = Date.now()): boolean {
  const t = Date.parse(expiresAt)
  return !Number.isNaN(t) && t <= now
}

export function decisionErrorMessage(e: unknown): string {
  if (!(e instanceof ApiError)) return String(e)
  switch (e.code) {
    case 'already_decided':
      return 'Already decided (by someone else or by the expiry timer).'
    case 'approval_expired':
      return 'The approval expired: no action will run and the incident escalates.'
    case 'forbidden':
      return 'Your role cannot decide approvals (operator required).'
    case 'validation_error':
      return `Invalid request: ${e.message}`
    default:
      return e.message
  }
}
