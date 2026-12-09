import { getApiBaseUrl } from '../config'
import type { Mode } from '../identity'

export interface CreateSessionBody {
  netid: string
  scenario_id: string
  mode: Mode
}

/**
 * Thrown when the API refuses a new session because the concurrency cap is
 * reached (503 `SITE_FULL`). Carries a `code`, so the intro screen shows its
 * own copy rather than the generic create failure.
 */
export class SiteFullError extends Error {
  readonly code = 'SITE_FULL'
  constructor(message = 'BRIDGE is at capacity right now.') {
    super(message)
    this.name = 'SiteFullError'
  }
}

/** True for the cap's 503 body: `{"detail": {"code": "SITE_FULL", ...}}`. */
async function isSiteFull(res: Response): Promise<boolean> {
  if (res.status !== 503) return false
  try {
    const body: unknown = await res.json()
    const detail = (body as { detail?: { code?: unknown } } | null)?.detail
    return detail?.code === 'SITE_FULL'
  } catch {
    return false
  }
}

/**
 * Create the session record and get its server-issued id
 * (`<scenario_id>--<uuid>`), which every voice call then uses. No retry: the
 * intro screen surfaces the failure and the student tries Begin again. A full
 * site throws `SiteFullError`; any other failure a plain `Error`.
 */
export async function createSession(
  body: CreateSessionBody,
): Promise<{ session_id: string }> {
  const res = await fetch(`${getApiBaseUrl()}/sessions`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) {
    if (await isSiteFull(res)) throw new SiteFullError()
    throw new Error(`Failed to create the session (HTTP ${res.status})`)
  }
  const payload: unknown = await res.json()
  const id = (payload as { session_id?: unknown } | null)?.session_id
  if (typeof id !== 'string' || !id.startsWith(`${body.scenario_id}--`)) {
    throw new Error('Session response did not match the expected shape')
  }
  return { session_id: id }
}
