/**
 * The de-identified results API contract (`api/admin.py` + `api/aggregates.py`).
 * Nothing here can identify a student: no NetID, transcript, session id or any
 * one session's result. A performance section built from fewer than `k`
 * sessions (students, for an attempt bucket) arrives as `{n, suppressed: true}`
 * with no numbers at all.
 */

export interface Suppressed {
  n: number
  suppressed: true
}

export interface Usage {
  sessions: number
  students: number
  voice: number
  text: number
  in_progress: number
  never_connected: number
}

export type OutcomeKey =
  'goal' | 'end_action' | 'timeout' | 'max' | 'abandoned' | 'other'

export interface Outcomes {
  n: number
  suppressed: false
  completed: number
  counts: Record<OutcomeKey, number>
  success_rate: number | null
  median_duration_s: number | null
  mean_start_escalation: number | null
  mean_final_escalation: number | null
  mean_helpful: number | null
  mean_escalating: number | null
}

export type Tone = 'helpful' | 'neutral' | 'escalating'

export interface ActionRow {
  type: string
  desc: string
  point_change: number
  tone: Tone
  detections: number
  sessions_using: number
  share: number | null
}

export interface Actions {
  n: number
  suppressed: false
  items: ActionRow[]
}

export type AttemptBucket = '1' | '2' | '3+'

export interface Attempt {
  attempt: AttemptBucket
  n: number
  suppressed: false
  students: number
  success_rate: number | null
  mean_final_escalation: number | null
}

export type AttemptCell = Attempt | (Suppressed & { attempt: AttemptBucket })

export interface Block {
  usage: Usage
  outcomes: Outcomes | Suppressed
  progression: AttemptCell[]
}

export interface ScenarioStats extends Block {
  scenario_id: string
  title: string
  max_escalation: number | null
  actions: Actions | Suppressed
}

export interface Stats {
  generated_at: string
  k: number
  overall: Block
  scenarios: ScenarioStats[]
}

export interface FeedItem {
  scenario_title: string
  ended_at: string
}

export interface FeedPage {
  items: FeedItem[]
  next_before: string | null
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function isBlock(value: unknown): value is Block {
  return (
    isObject(value) &&
    isObject(value.usage) &&
    isObject(value.outcomes) &&
    Array.isArray(value.progression)
  )
}

export function isStats(value: unknown): value is Stats {
  return (
    isObject(value) &&
    typeof value.generated_at === 'string' &&
    typeof value.k === 'number' &&
    isBlock(value.overall) &&
    Array.isArray(value.scenarios) &&
    value.scenarios.every(
      (s) =>
        isBlock(s) &&
        typeof (s as unknown as Record<string, unknown>).title === 'string' &&
        isObject((s as unknown as Record<string, unknown>).actions),
    )
  )
}

export function isFeedPage(value: unknown): value is FeedPage {
  return (
    isObject(value) &&
    Array.isArray(value.items) &&
    value.items.every(
      (i) =>
        isObject(i) &&
        typeof i.scenario_title === 'string' &&
        typeof i.ended_at === 'string',
    ) &&
    (value.next_before === null || typeof value.next_before === 'string')
  )
}

export function isSuppressed(value: {
  suppressed: boolean
}): value is Suppressed {
  return value.suppressed
}
