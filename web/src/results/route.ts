import { useSyncExternalStore } from 'react'

/**
 * The results page lives at `#/results`. A hash route needs no hosting rewrite
 * rule (a path route would 404 on a direct load). Anything under it, such as
 * an old `#/results/<session_id>` link, opens the same dashboard: there are no
 * per-session pages.
 */

const PREFIX = '#/results'

export function isResultsHash(hash: string): boolean {
  return hash === PREFIX || hash.startsWith(`${PREFIX}/`)
}

function subscribe(onChange: () => void) {
  window.addEventListener('hashchange', onChange)
  return () => window.removeEventListener('hashchange', onChange)
}

/** The current `location.hash`, re-rendering on every `hashchange`. */
export function useHash(): string {
  return useSyncExternalStore(subscribe, () => window.location.hash)
}
