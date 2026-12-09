import { useEffect, useState } from 'react'
import { getFeed } from './api'
import { clock, dayLabel } from './format'
import type { FeedItem } from './types'

/**
 * Completed games, newest first, grouped by day: the scenario and the time it
 * ended, nothing else (no outcome, no student). "Load more" pages back with
 * the server's `next_before` cursor. Remount (a new `key`) to refresh.
 */
function CompletionFeed({
  token,
  onFailure,
}: {
  token: string
  onFailure: (cause: unknown, fallback: string) => string | null
}) {
  const [items, setItems] = useState<FeedItem[] | null>(null)
  const [next, setNext] = useState<string | null>(null)
  const [cursor, setCursor] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    getFeed(token, cursor).then(
      (page) => {
        if (!live) return
        setItems((prev) =>
          cursor && prev ? [...prev, ...page.items] : page.items,
        )
        setNext(page.next_before)
        setLoading(false)
      },
      (cause: unknown) => {
        if (!live) return
        setError(onFailure(cause, 'Could not load the feed.'))
        setLoading(false)
      },
    )
    return () => {
      live = false
    }
  }, [token, cursor, onFailure])

  const days: { label: string; items: FeedItem[] }[] = []
  for (const item of items ?? []) {
    const label = dayLabel(item.ended_at)
    const last = days[days.length - 1]
    if (last?.label === label) last.items.push(item)
    else days.push({ label, items: [item] })
  }

  return (
    <section
      aria-labelledby="feed-title"
      className="flex flex-col gap-4 rounded-card border border-edge bg-surface p-5 sm:p-6 lg:max-h-[calc(100vh-3rem)] lg:overflow-y-auto"
    >
      <header className="flex flex-col gap-1">
        <h2 id="feed-title" className="text-base font-semibold text-ink">
          Recently completed
        </h2>
        <p className="text-xs text-ink-muted">Scenario and finish time only</p>
      </header>

      {error ? (
        <p role="alert" className="text-sm text-bad">
          {error}
        </p>
      ) : items === null ? (
        <p className="text-sm text-ink-muted">Loading…</p>
      ) : items.length === 0 ? (
        <p className="text-sm text-ink-muted">No completed sessions yet.</p>
      ) : (
        <div className="flex flex-col gap-5">
          {days.map((day) => (
            <div key={day.label} className="flex flex-col gap-2">
              <h3 className="text-[0.7rem] font-semibold tracking-[0.16em] text-ink-muted uppercase">
                {day.label}
              </h3>
              <ol className="relative flex flex-col gap-0.5 border-l border-edge pl-4">
                {day.items.map((item, i) => (
                  <li
                    key={`${item.ended_at}-${i}`}
                    data-feed-item
                    className="relative flex items-baseline justify-between gap-3 py-1.5 text-sm"
                  >
                    <span
                      aria-hidden="true"
                      className="absolute top-1/2 -left-[1.3rem] size-2 -translate-y-1/2 rounded-full bg-accent ring-4 ring-surface"
                    />
                    <span
                      className="min-w-0 truncate text-ink"
                      title={item.scenario_title}
                    >
                      {item.scenario_title}
                      <span className="text-ink-muted"> completed</span>
                    </span>
                    <time
                      dateTime={item.ended_at}
                      className="shrink-0 text-xs text-ink-muted tabular-nums"
                    >
                      {clock(item.ended_at)}
                    </time>
                  </li>
                ))}
              </ol>
            </div>
          ))}
          {next && (
            <button
              type="button"
              disabled={loading}
              onClick={() => {
                setLoading(true)
                setCursor(next)
              }}
              className="cursor-pointer self-start rounded-full border border-edge px-4 py-1.5 text-xs text-ink-muted transition hover:border-accent hover:text-ink focus-visible:ring-2 focus-visible:ring-accent focus-visible:outline-none disabled:cursor-wait disabled:opacity-60"
            >
              {loading ? 'Loading…' : 'Load more'}
            </button>
          )}
        </div>
      )}
    </section>
  )
}

export default CompletionFeed
