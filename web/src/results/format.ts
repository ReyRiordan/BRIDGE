/** Seconds → `m:ss` (whole seconds, floored). */
export function minSec(t: number): string {
  const total = Math.max(0, Math.floor(t))
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`
}

/** A 0–1 rate as a whole percent: `0.4167` → `42%`. `null` → `—`. */
export function pct(rate: number | null): string {
  return rate === null ? '—' : `${Math.round(rate * 100)}%`
}

/** One decimal, trailing `.0` dropped: `3.25` → `3.3`, `4` → `4`. */
export function oneDp(n: number | null): string {
  if (n === null) return '—'
  return String(Math.round(n * 10) / 10)
}

/** A point delta with a real minus sign: `−3`, `+2`, `0`. */
export function signed(n: number): string {
  if (n < 0) return `−${Math.abs(n)}`
  if (n > 0) return `+${n}`
  return '0'
}

/** A readable local date and time: `Dec 9, 2:14 PM`, with the year if not this year's. */
export function dateTime(iso: string, now: Date = new Date()): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString(undefined, {
    ...(d.getFullYear() === now.getFullYear() ? {} : { year: 'numeric' }),
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  })
}

/** `Today`, `Yesterday`, or a date: the feed's day headings. */
export function dayLabel(iso: string, now: Date = new Date()): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const startOf = (x: Date) =>
    new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime()
  const days = Math.round((startOf(now) - startOf(d)) / 86_400_000)
  if (days === 0) return 'Today'
  if (days === 1) return 'Yesterday'
  return d.toLocaleDateString(undefined, {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    ...(d.getFullYear() === now.getFullYear() ? {} : { year: 'numeric' }),
  })
}

/** A local clock time: `2:14 PM`. */
export function clock(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
}
