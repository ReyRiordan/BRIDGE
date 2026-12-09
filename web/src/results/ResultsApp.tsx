import { useCallback, useEffect, useState } from 'react'
import CompletionFeed from './CompletionFeed'
import LoginForm from './LoginForm'
import StatsDashboard from './StatsDashboard'
import { Unauthorized, clearToken, getStats, loadToken, saveToken } from './api'
import { dateTime } from './format'
import type { Stats } from './types'

const EXPIRED = 'Your sign-in has expired. Enter the password again.'

function message(cause: unknown, fallback: string): string {
  return cause instanceof Error ? cause.message : fallback
}

/**
 * The researchers' results page (`#/results`), unlinked from the student UI.
 * De-identified by construction: the server only ever sends aggregates and a
 * scenario-and-time feed (`api/aggregates.py`). Gated on a server-issued token
 * held in `sessionStorage`; any 401 drops it and shows the login form again.
 */
function ResultsApp() {
  const [token, setToken] = useState<string | null>(() => loadToken())
  const [notice, setNotice] = useState<string | null>(null)
  const [stats, setStats] = useState<Stats | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [selected, setSelected] = useState('all')
  const [reload, setReload] = useState(0)

  const signOut = useCallback((why: string | null) => {
    clearToken()
    setToken(null)
    setStats(null)
    setNotice(why)
  }, [])

  const onFailure = useCallback(
    (cause: unknown, fallback: string): string | null => {
      if (cause instanceof Unauthorized) {
        signOut(EXPIRED)
        return null
      }
      return message(cause, fallback)
    },
    [signOut],
  )

  useEffect(() => {
    if (token === null) return
    let live = true
    getStats(token).then(
      (s) => {
        if (!live) return
        setStats(s)
        setError(null)
      },
      (cause: unknown) => {
        if (live) setError(onFailure(cause, 'Could not load the statistics.'))
      },
    )
    return () => {
      live = false
    }
  }, [token, reload, onFailure])

  if (token === null) {
    return (
      <LoginForm
        notice={notice}
        onToken={(t) => {
          saveToken(t)
          setNotice(null)
          setToken(t)
        }}
      />
    )
  }

  return (
    <div className="mx-auto flex min-h-screen w-full max-w-7xl flex-col gap-8 px-4 py-6 sm:px-6 lg:py-10">
      <header className="flex flex-wrap items-center gap-x-4 gap-y-3">
        <div className="flex items-baseline gap-3">
          <span className="text-xl font-semibold tracking-[0.24em] text-ink">
            BRIDGE
          </span>
          <span className="text-xs font-semibold tracking-[0.24em] text-accent uppercase">
            Results
          </span>
        </div>
        <span
          title={
            stats
              ? `Aggregates only. Groups under ${stats.k} are hidden. No student is ever named.`
              : 'Aggregates only. No student is ever named.'
          }
          className="inline-flex items-center gap-1.5 rounded-full border border-edge bg-surface px-3 py-1 text-xs text-ink-muted"
        >
          <span
            aria-hidden="true"
            className="size-1.5 rounded-full bg-viz-goal"
          />
          De-identified
        </span>
        <nav className="ml-auto flex items-center gap-4 text-xs text-ink-muted">
          {stats && (
            <span className="hidden sm:inline">
              Updated {dateTime(stats.generated_at)}
            </span>
          )}
          <button
            type="button"
            onClick={() => setReload((n) => n + 1)}
            className="cursor-pointer hover:text-ink focus-visible:text-ink focus-visible:outline-none"
          >
            Refresh
          </button>
          <button
            type="button"
            onClick={() => signOut(null)}
            className="cursor-pointer hover:text-ink focus-visible:text-ink focus-visible:outline-none"
          >
            Sign out
          </button>
        </nav>
      </header>

      <div className="grid grid-cols-[minmax(0,1fr)] gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <main className="min-w-0">
          {error ? (
            <p role="alert" className="text-sm text-bad">
              {error}
            </p>
          ) : stats === null ? (
            <p className="text-sm text-ink-muted">Loading statistics…</p>
          ) : (
            <StatsDashboard
              stats={stats}
              selected={selected}
              onSelect={setSelected}
            />
          )}
        </main>
        <aside className="lg:sticky lg:top-6 lg:self-start">
          <CompletionFeed key={reload} token={token} onFailure={onFailure} />
        </aside>
      </div>

      {stats && (
        <footer className="text-xs leading-relaxed text-ink-muted">
          All-time figures. Results from groups of fewer than {stats.k} sessions
          (or {stats.k} students, for attempt numbers) are hidden. Students are
          counted but never named, and transcripts are not shown.
        </footer>
      )}
    </div>
  )
}

export default ResultsApp
