import { render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import { fmtAbsolute } from '../lib/format'
import { Bar, ErrorBanner, RelativeTime, SeverityBadge, StateBadge, TierBadge, fmtDuration } from './ui'

describe('RelativeTime', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-05T10:15:30Z'))
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('shows the age and the absolute time as a title', () => {
    render(<RelativeTime ts="2026-12-05T10:12:30Z" />)
    const el = screen.getByText('3m ago')
    expect(el.tagName).toBe('TIME')
    expect(el.getAttribute('datetime')).toBe('2026-12-05T10:12:30Z')
    expect(el.getAttribute('title')).toBe(fmtAbsolute('2026-12-05T10:12:30Z'))
  })

  it('renders a dash when there is no timestamp', () => {
    render(<RelativeTime ts={null} />)
    expect(screen.getByText('—')).toBeTruthy()
  })
})

describe('badges and bars', () => {
  it('maps severity, state and tier to labelled badges', () => {
    render(
      <>
        <SeverityBadge severity="critical" />
        <StateBadge state="AWAITING_APPROVAL" />
        <TierBadge tier="T2" />
      </>,
    )
    expect(screen.getByText('critical').className).toContain('sev-critical')
    expect(screen.getByText('awaiting approval').className).toContain('tone-warn')
    expect(screen.getByText('T2').getAttribute('title')).toMatch(/approval/)
  })

  it('renders a confidence meter as a percentage', () => {
    render(<Bar value={0.86} />)
    const meter = screen.getByRole('meter')
    expect(meter.getAttribute('aria-valuenow')).toBe('0.86')
    expect(screen.getByText('86%')).toBeTruthy()
  })

  it('ErrorBanner renders nothing without an error and the code with one', () => {
    const { container } = render(<ErrorBanner error={undefined} />)
    expect(container.innerHTML).toBe('')
    render(<ErrorBanner error={new ApiError(403, 'chaos_disabled', 'Chaos is disabled')} />)
    expect(screen.getByRole('alert').textContent).toContain('chaos_disabled')
  })

  it('re-exports fmtDuration', () => {
    expect(fmtDuration(185)).toBe('3m 05s')
  })
})
