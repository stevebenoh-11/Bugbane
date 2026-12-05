import { describe, expect, it } from 'vitest'
import { fmtCountdown, fmtDuration, fmtPct, fmtRelative, mean } from './format'
import { layoutDepths } from './graphLayout'

describe('fmtDuration', () => {
  it.each([
    [0, '0s'],
    [42, '42s'],
    [59.6, '1m 00s'],
    [185, '3m 05s'],
    [3600, '1h 00m'],
    [3725, '1h 02m'],
  ])('%s s → %s', (input, out) => {
    expect(fmtDuration(input)).toBe(out)
  })

  it('renders missing or invalid values as a dash', () => {
    expect(fmtDuration(null)).toBe('—')
    expect(fmtDuration(undefined)).toBe('—')
    expect(fmtDuration(Number.NaN)).toBe('—')
    expect(fmtDuration(-1)).toBe('—')
  })
})

describe('fmtRelative', () => {
  const now = Date.parse('2026-12-05T10:15:30Z')
  it.each([
    ['2026-12-05T10:15:28Z', 'just now'],
    ['2026-12-05T10:14:48Z', '42s ago'],
    ['2026-12-05T10:12:30Z', '3m ago'],
    ['2026-12-05T08:15:30Z', '2h ago'],
    ['2026-12-01T10:15:30Z', '4d ago'],
    ['2026-12-05T10:18:30Z', 'in 3m'],
  ])('%s → %s', (ts, out) => {
    expect(fmtRelative(ts, now)).toBe(out)
  })

  it('handles missing and unparsable timestamps', () => {
    expect(fmtRelative(null, now)).toBe('—')
    expect(fmtRelative('not a date', now)).toBe('—')
  })
})

describe('fmtCountdown', () => {
  const now = Date.parse('2026-12-05T10:20:00Z')
  it('counts down to the expiry and stops at zero', () => {
    expect(fmtCountdown('2026-12-05T10:29:35Z', now)).toBe('9:35')
    expect(fmtCountdown('2026-12-05T11:20:05Z', now)).toBe('1:00:05')
    expect(fmtCountdown('2026-12-05T10:19:00Z', now)).toBe('0:00')
  })
})

describe('small helpers', () => {
  it('formats percentages and means', () => {
    expect(fmtPct(0.857)).toBe('86%')
    expect(fmtPct(null)).toBe('—')
    expect(mean([10, null, 20, undefined])).toBe(15)
    expect(mean([])).toBeNull()
  })

  it('lays the call graph out by longest call depth and survives cycles', () => {
    const d = layoutDepths(
      ['gateway', 'orders', 'payments', 'inventory', 'shop-db'],
      [
        { source: 'gateway', target: 'orders' },
        { source: 'gateway', target: 'inventory' },
        { source: 'orders', target: 'payments' },
        { source: 'payments', target: 'shop-db' },
        { source: 'inventory', target: 'shop-db' },
      ],
    )
    expect(Object.fromEntries(d)).toEqual({ gateway: 0, orders: 1, inventory: 1, payments: 2, 'shop-db': 3 })
    const cyclic = layoutDepths(
      ['a', 'b'],
      [
        { source: 'a', target: 'b' },
        { source: 'b', target: 'a' },
      ],
    )
    expect(cyclic.size).toBe(2)
  })
})
