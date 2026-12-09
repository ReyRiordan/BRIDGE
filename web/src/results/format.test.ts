import { dayLabel, minSec, oneDp, pct, signed } from './format'

describe('format', () => {
  it.each([
    [0, '0:00'],
    [65, '1:05'],
    [212.4, '3:32'],
    [-3, '0:00'],
  ])('minSec(%s) → %s', (t, out) => expect(minSec(t)).toBe(out))

  it('pct', () => {
    expect(pct(0.4167)).toBe('42%')
    expect(pct(1)).toBe('100%')
    expect(pct(null)).toBe('—')
  })

  it('oneDp', () => {
    expect(oneDp(3.25)).toBe('3.3')
    expect(oneDp(4)).toBe('4')
    expect(oneDp(null)).toBe('—')
  })

  it('signed uses a real minus', () => {
    expect(signed(-3)).toBe('−3')
    expect(signed(2)).toBe('+2')
    expect(signed(0)).toBe('0')
  })

  it('dayLabel', () => {
    const now = new Date(2026, 11, 9, 15, 0)
    expect(dayLabel(new Date(2026, 11, 9, 1, 0).toISOString(), now)).toBe(
      'Today',
    )
    expect(dayLabel(new Date(2026, 11, 8, 23, 0).toISOString(), now)).toBe(
      'Yesterday',
    )
    expect(dayLabel('nonsense', now)).toBe('nonsense')
  })
})
