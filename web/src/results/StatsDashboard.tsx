import type { ReactNode } from 'react'
import { minSec, oneDp, pct, signed } from './format'
import {
  isSuppressed,
  type ActionRow,
  type Actions,
  type AttemptCell,
  type Block,
  type OutcomeKey,
  type Outcomes,
  type ScenarioStats,
  type Stats,
  type Suppressed,
  type Tone,
} from './types'

/**
 * The de-identified dashboard: all-time aggregates, overall or for one
 * scenario. Pure over `(stats, selected)`. Every number comes from the server
 * (`api/aggregates.py`); a section the server suppressed shows a lock note,
 * never a number.
 */

const ALL = 'all'

const OUTCOME_ORDER: OutcomeKey[] = [
  'goal',
  'end_action',
  'timeout',
  'max',
  'abandoned',
  'other',
]

const OUTCOME_LABEL: Record<OutcomeKey, string> = {
  goal: 'Reached goal',
  end_action: 'Ended by action',
  timeout: 'Timed out',
  max: 'Escalated to max',
  abandoned: 'Abandoned',
  other: 'Other ending',
}

// Lookup objects, never interpolation: Tailwind v4 scans source as text.
const OUTCOME_FILL: Record<OutcomeKey, string> = {
  goal: 'bg-viz-goal',
  end_action: 'bg-viz-end',
  timeout: 'bg-viz-timeout',
  max: 'bg-viz-max',
  abandoned: 'bg-viz-gone',
  other: 'bg-viz-other',
}

const TONE_FILL: Record<Tone, string> = {
  helpful: 'bg-viz-helpful',
  neutral: 'bg-viz-neutral',
  escalating: 'bg-viz-escalating',
}

const TONE_LABEL: Record<Tone, string> = {
  helpful: 'De-escalating',
  neutral: 'No effect',
  escalating: 'Escalating',
}

const TONE_ORDER: Tone[] = ['helpful', 'neutral', 'escalating']

interface Props {
  stats: Stats
  selected: string
  onSelect: (id: string) => void
}

function StatsDashboard({ stats, selected, onSelect }: Props) {
  const scenario = stats.scenarios.find((s) => s.scenario_id === selected)
  const block: Block = scenario ?? stats.overall

  return (
    <div className="flex flex-col gap-6">
      <ScenarioTabs
        stats={stats}
        selected={scenario ? selected : ALL}
        onSelect={onSelect}
      />

      <Kpis block={block} k={stats.k} />

      <div className="grid gap-6 xl:grid-cols-2">
        <Card
          title="How sessions ended"
          subtitle="Finished sessions, including ones the student left"
        >
          {scenario ? (
            <OutcomeDetail outcomes={block.outcomes} k={stats.k} />
          ) : (
            <OutcomesByScenario stats={stats} />
          )}
        </Card>

        <Card
          title="Escalation, start → finish"
          subtitle="Mean across completed games · lower is calmer"
        >
          {scenario ? (
            <EscalationDetail scenario={scenario} k={stats.k} />
          ) : (
            <div className="flex flex-col gap-4">
              {stats.scenarios.map((s) => (
                <EscalationRow
                  key={s.scenario_id}
                  scenario={s}
                  k={stats.k}
                  labelled
                />
              ))}
            </div>
          )}
        </Card>
      </div>

      {scenario && (
        <Card
          title="De-escalation moves"
          subtitle="Share of finished sessions where the referee detected each action at least once"
        >
          <ActionBars actions={scenario.actions} k={stats.k} />
        </Card>
      )}

      <Card
        title="Practice effect"
        subtitle={`Completed games by the student's attempt number at ${
          scenario ? 'this scenario' : 'each scenario'
        }`}
      >
        <Progression cells={block.progression} k={stats.k} />
      </Card>
    </div>
  )
}

export default StatsDashboard

// --- chrome -----------------------------------------------------------------

function ScenarioTabs({ stats, selected, onSelect }: Props) {
  const tabs = [
    { id: ALL, label: 'All scenarios' },
    ...stats.scenarios.map((s) => ({ id: s.scenario_id, label: s.title })),
  ]
  return (
    <div role="tablist" aria-label="Scenario" className="flex flex-wrap gap-2">
      {tabs.map((tab) => {
        const active = tab.id === selected
        return (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onSelect(tab.id)}
            title={tab.label}
            className={`max-w-full cursor-pointer truncate rounded-full border px-4 py-1.5 text-sm transition focus-visible:ring-2 focus-visible:ring-accent focus-visible:outline-none ${
              active
                ? 'border-accent bg-accent/15 text-ink'
                : 'border-edge bg-surface text-ink-muted hover:border-ink-muted hover:text-ink'
            }`}
          >
            {tab.label}
          </button>
        )
      })}
    </div>
  )
}

function Card({
  title,
  subtitle,
  children,
}: {
  title: string
  subtitle?: string
  children: ReactNode
}) {
  return (
    <section className="flex flex-col gap-5 rounded-card border border-edge bg-surface p-5 sm:p-6">
      <header className="flex flex-col gap-1">
        <h2 className="text-base font-semibold text-ink">{title}</h2>
        {subtitle && <p className="text-xs text-ink-muted">{subtitle}</p>}
      </header>
      {children}
    </section>
  )
}

/** The note a suppressed section shows in place of its numbers. */
function Hidden({
  n,
  k,
  unit = 'finished sessions',
  compact = false,
}: {
  n: number
  k: number
  unit?: string
  compact?: boolean
}) {
  const why = `Fewer than ${k} ${unit} so far (${n}). Hidden so no single student's result can be read off.`
  return (
    <p
      data-suppressed
      title={why}
      className={`flex items-center gap-2 rounded-lg border border-dashed border-edge text-ink-muted ${
        compact
          ? 'shrink-0 px-2.5 py-1 text-xs whitespace-nowrap'
          : 'px-4 py-3 text-sm'
      }`}
    >
      <LockIcon />
      <span>{compact ? `< ${k} ${unit}` : why}</span>
    </p>
  )
}

function LockIcon() {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 16 16"
      className="size-3.5 shrink-0 fill-none stroke-current"
      strokeWidth="1.5"
    >
      <rect x="3" y="7" width="10" height="7" rx="1.5" />
      <path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2" />
    </svg>
  )
}

/** A hover/focus tooltip for a chart mark; the mark also carries `aria-label`. */
function Tip({ children }: { children: ReactNode }) {
  return (
    <span
      role="tooltip"
      className="pointer-events-none absolute bottom-full left-1/2 z-10 mb-2 hidden -translate-x-1/2 rounded-md border border-edge bg-canvas px-2.5 py-1.5 text-xs whitespace-nowrap text-ink shadow-lg group-hover:block group-focus-visible:block"
    >
      {children}
    </span>
  )
}

// --- KPIs -------------------------------------------------------------------

function Kpis({ block, k }: { block: Block; k: number }) {
  const { usage, outcomes } = block
  const shown = isSuppressed(outcomes) ? null : outcomes
  const modeTotal = usage.voice + usage.text
  return (
    <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
      <Kpi
        label="Sessions"
        value={String(usage.sessions)}
        note={
          usage.in_progress
            ? `${usage.in_progress} in progress`
            : 'connected sessions'
        }
      />
      <Kpi
        label="Students"
        value={String(usage.students)}
        note="distinct, never named"
      />
      <Kpi
        label="Success rate"
        value={shown ? pct(shown.success_rate) : null}
        note={shown ? `of ${shown.completed} completed games` : undefined}
        k={k}
      />
      <Kpi
        label="Median time"
        value={
          shown?.median_duration_s != null
            ? minSec(shown.median_duration_s)
            : shown
              ? '—'
              : null
        }
        note={shown ? 'per completed game' : undefined}
        k={k}
      />
      <Kpi
        label="Voice · Text"
        value={
          modeTotal
            ? `${pct(usage.voice / modeTotal)} · ${pct(usage.text / modeTotal)}`
            : '—'
        }
        note={`${usage.voice} voice, ${usage.text} typed`}
      />
    </dl>
  )
}

function Kpi({
  label,
  value,
  note,
  k,
}: {
  label: string
  /** `null` when the server suppressed it. */
  value: string | null
  note?: string
  k?: number
}) {
  return (
    <div className="flex flex-col gap-1 rounded-card border border-edge bg-surface px-4 py-3.5">
      <dt className="text-[0.7rem] font-semibold tracking-[0.16em] text-ink-muted uppercase">
        {label}
      </dt>
      {value === null ? (
        <dd
          data-suppressed
          className="flex items-center gap-1.5 py-1.5 text-sm text-ink-muted"
          title={`Hidden until there are at least ${k} finished sessions.`}
        >
          <LockIcon /> &lt; {k} sessions
        </dd>
      ) : (
        <dd className="text-2xl font-semibold text-ink tabular-nums">
          {value}
        </dd>
      )}
      {note && value !== null && (
        <dd className="text-xs text-ink-muted">{note}</dd>
      )}
    </div>
  )
}

// --- outcomes ---------------------------------------------------------------

function OutcomeBar({
  outcomes,
  label,
}: {
  outcomes: Outcomes
  label: string
}) {
  const parts = OUTCOME_ORDER.filter((key) => outcomes.counts[key] > 0)
  return (
    <div
      role="img"
      aria-label={`${label}: ${parts
        .map((key) => `${OUTCOME_LABEL[key]} ${outcomes.counts[key]}`)
        .join(', ')}`}
      className="flex h-3.5 w-full gap-0.5"
    >
      {parts.map((key) => {
        const count = outcomes.counts[key]
        return (
          <span
            key={key}
            tabIndex={0}
            data-outcome={key}
            className={`group relative h-full rounded-[4px] outline-none first:rounded-l-full last:rounded-r-full hover:brightness-125 focus-visible:ring-2 focus-visible:ring-accent ${OUTCOME_FILL[key]}`}
            style={{ flexGrow: count, flexBasis: 0, minWidth: '0.375rem' }}
          >
            <Tip>
              {OUTCOME_LABEL[key]} · {count} ({pct(count / outcomes.n)})
            </Tip>
          </span>
        )
      })}
    </div>
  )
}

function OutcomeLegend({ outcomes }: { outcomes: Outcomes }) {
  return (
    <ul className="grid grid-cols-1 gap-x-8 gap-y-2 sm:grid-cols-2">
      {OUTCOME_ORDER.map((key) => {
        const count = outcomes.counts[key]
        if (count === 0 && (key === 'other' || key === 'end_action'))
          return null
        return (
          <li key={key} className="flex items-baseline gap-2 text-sm">
            <span
              aria-hidden="true"
              className={`size-2.5 shrink-0 translate-y-[1px] rounded-[3px] ${OUTCOME_FILL[key]}`}
            />
            <span className="whitespace-nowrap text-ink-muted">
              {OUTCOME_LABEL[key]}
            </span>
            <span className="ml-auto font-medium text-ink tabular-nums">
              {pct(count / outcomes.n)}
            </span>
          </li>
        )
      })}
    </ul>
  )
}

function OutcomeDetail({
  outcomes,
  k,
}: {
  outcomes: Outcomes | Suppressed
  k: number
}) {
  if (isSuppressed(outcomes)) return <Hidden n={outcomes.n} k={k} />
  return (
    <div className="flex flex-col gap-5">
      <OutcomeBar outcomes={outcomes} label="Outcomes" />
      <OutcomeLegend outcomes={outcomes} />
      <p className="text-xs text-ink-muted">
        {outcomes.n} finished sessions · {outcomes.completed} reached an ending
      </p>
    </div>
  )
}

function OutcomesByScenario({ stats }: { stats: Stats }) {
  const overall = stats.overall.outcomes
  return (
    <div className="flex flex-col gap-5">
      {isSuppressed(overall) ? (
        <Hidden n={overall.n} k={stats.k} />
      ) : (
        <>
          <OutcomeLegend outcomes={overall} />
          <div className="flex flex-col gap-1.5">
            <RowLabel
              title="All scenarios"
              detail={`n = ${overall.n}`}
              strong
            />
            <OutcomeBar outcomes={overall} label="All scenarios" />
          </div>
        </>
      )}
      <div className="flex flex-col gap-4 border-t border-edge pt-4">
        {stats.scenarios.map((s) => (
          <div key={s.scenario_id} className="flex flex-col gap-1.5">
            {isSuppressed(s.outcomes) ? (
              <div className="flex items-center justify-between gap-3">
                <RowLabel title={s.title} />
                <Hidden n={s.outcomes.n} k={stats.k} compact unit="sessions" />
              </div>
            ) : (
              <>
                <RowLabel
                  title={s.title}
                  detail={`${pct(s.outcomes.success_rate)} success · n = ${s.outcomes.n}`}
                />
                <OutcomeBar outcomes={s.outcomes} label={s.title} />
              </>
            )}
          </div>
        ))}
      </div>
    </div>
  )
}

function RowLabel({
  title,
  detail,
  strong = false,
}: {
  title: string
  detail?: string
  strong?: boolean
}) {
  return (
    <div className="flex items-baseline justify-between gap-3 text-sm">
      <span className={strong ? 'font-medium text-ink' : 'text-ink'}>
        {title}
      </span>
      {detail && (
        <span className="shrink-0 text-xs whitespace-nowrap text-ink-muted tabular-nums">
          {detail}
        </span>
      )}
    </div>
  )
}

// --- escalation -------------------------------------------------------------

function EscalationRow({
  scenario,
  k,
  labelled = false,
}: {
  scenario: ScenarioStats
  k: number
  labelled?: boolean
}) {
  const o = scenario.outcomes
  const head = labelled ? <RowLabel title={scenario.title} /> : null
  if (isSuppressed(o)) {
    if (!head) return <Hidden n={o.n} k={k} />
    return (
      <div className="flex items-center justify-between gap-3">
        {head}
        <Hidden n={o.n} k={k} compact unit="sessions" />
      </div>
    )
  }
  const max = scenario.max_escalation ?? 10
  const start = o.mean_start_escalation
  const end = o.mean_final_escalation
  if (start === null || end === null) {
    return (
      <div className="flex flex-col gap-1.5">
        {head}
        <p className="text-xs text-ink-muted">No completed games yet.</p>
      </div>
    )
  }
  const at = (v: number) => `${Math.min(100, Math.max(0, (v / max) * 100))}%`
  const lo = Math.min(start, end)
  const hi = Math.max(start, end)
  const calmer = end < start
  return (
    <div className="flex flex-col gap-2">
      {labelled && (
        <RowLabel
          title={scenario.title}
          detail={`${oneDp(start)} → ${oneDp(end)} (${signed(Math.round((end - start) * 10) / 10)})`}
        />
      )}
      <div
        role="img"
        aria-label={`${scenario.title}: mean escalation ${oneDp(start)} at the start, ${oneDp(end)} at the finish, on a 0 to ${max} scale`}
        className="relative h-6"
      >
        <div className="absolute inset-x-0 top-1/2 h-px -translate-y-1/2 bg-edge" />
        {Array.from({ length: max + 1 }, (_, i) => (
          <span
            key={i}
            aria-hidden="true"
            className="absolute top-1/2 h-1.5 w-px -translate-y-1/2 bg-edge"
            style={{ left: at(i) }}
          />
        ))}
        <span
          aria-hidden="true"
          className={`absolute top-1/2 h-0.5 -translate-y-1/2 ${calmer ? 'bg-viz-helpful' : 'bg-viz-escalating'}`}
          style={{ left: at(lo), width: `calc(${at(hi)} - ${at(lo)})` }}
        />
        <Dot left={at(start)} hollow label={`Start · mean ${oneDp(start)}`} />
        <Dot
          left={at(end)}
          label={`Finish · mean ${oneDp(end)}`}
          calmer={calmer}
        />
      </div>
      <div className="flex justify-between text-[0.7rem] text-ink-muted tabular-nums">
        <span>0 · calm</span>
        <span>{max} · max</span>
      </div>
    </div>
  )
}

function Dot({
  left,
  label,
  hollow = false,
  calmer = true,
}: {
  left: string
  label: string
  hollow?: boolean
  calmer?: boolean
}) {
  return (
    <span
      tabIndex={0}
      aria-label={label}
      className={`group absolute top-1/2 size-3 -translate-x-1/2 -translate-y-1/2 rounded-full ring-2 ring-surface outline-none focus-visible:ring-accent ${
        hollow
          ? 'border-2 border-ink-muted bg-surface'
          : calmer
            ? 'bg-viz-helpful'
            : 'bg-viz-escalating'
      }`}
      style={{ left }}
    >
      <Tip>{label}</Tip>
    </span>
  )
}

function EscalationDetail({
  scenario,
  k,
}: {
  scenario: ScenarioStats
  k: number
}) {
  const o = scenario.outcomes
  return (
    <div className="flex flex-col gap-5">
      <EscalationRow scenario={scenario} k={k} />
      {!isSuppressed(o) && (
        <dl className="grid grid-cols-2 gap-3 border-t border-edge pt-4">
          <MiniStat label="Mean start" value={oneDp(o.mean_start_escalation)} />
          <MiniStat
            label="Mean finish"
            value={oneDp(o.mean_final_escalation)}
          />
          <MiniStat
            label="Helpful moves / game"
            value={oneDp(o.mean_helpful)}
          />
          <MiniStat
            label="Escalating moves / game"
            value={oneDp(o.mean_escalating)}
          />
        </dl>
      )}
    </div>
  )
}

function MiniStat({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="text-xs text-ink-muted">{label}</dt>
      <dd className="text-lg font-semibold text-ink tabular-nums">{value}</dd>
    </div>
  )
}

// --- actions ----------------------------------------------------------------

function ActionBars({
  actions,
  k,
}: {
  actions: Actions | Suppressed
  k: number
}) {
  if (isSuppressed(actions)) return <Hidden n={actions.n} k={k} />
  if (actions.items.length === 0) {
    return (
      <p className="text-sm text-ink-muted">
        This scenario defines no actions.
      </p>
    )
  }
  const groups = TONE_ORDER.map((tone) => ({
    tone,
    rows: actions.items
      .filter((a) => a.tone === tone)
      .sort((a, b) => (b.share ?? 0) - (a.share ?? 0)),
  })).filter((g) => g.rows.length > 0)

  return (
    <div className="flex flex-col gap-6">
      <ul className="flex flex-wrap gap-x-5 gap-y-2 text-xs text-ink-muted">
        {groups.map(({ tone }) => (
          <li key={tone} className="flex items-center gap-2">
            <span
              aria-hidden="true"
              className={`size-2.5 rounded-[3px] ${TONE_FILL[tone]}`}
            />
            {TONE_LABEL[tone]}
          </li>
        ))}
        <li className="ml-auto">n = {actions.n} finished sessions</li>
      </ul>
      {groups.map(({ tone, rows }) => (
        <div key={tone} className="flex flex-col gap-3">
          <h3 className="text-[0.7rem] font-semibold tracking-[0.16em] text-ink-muted uppercase">
            {TONE_LABEL[tone]}
          </h3>
          {rows.map((row) => (
            <ActionBar key={row.type} row={row} />
          ))}
        </div>
      ))}
    </div>
  )
}

function ActionBar({ row }: { row: ActionRow }) {
  const share = row.share ?? 0
  return (
    <div
      data-action={row.type}
      className="grid grid-cols-1 gap-1.5 sm:grid-cols-[minmax(0,15rem)_1fr] sm:items-center sm:gap-4"
    >
      <div className="flex min-w-0 items-baseline gap-2 text-sm">
        <span className="truncate text-ink" title={row.desc || row.type}>
          {row.type}
        </span>
        <span className="shrink-0 text-xs text-ink-muted tabular-nums">
          {signed(row.point_change)}
        </span>
      </div>
      <div className="flex items-center gap-3">
        <div className="relative h-2.5 flex-1 rounded-full bg-surface-raised">
          <span
            tabIndex={0}
            aria-label={`${row.type}: used in ${pct(row.share)} of sessions, ${row.detections} detections`}
            className={`group absolute inset-y-0 left-0 rounded-full outline-none hover:brightness-125 focus-visible:ring-2 focus-visible:ring-accent ${TONE_FILL[row.tone]}`}
            style={{
              width: `${share * 100}%`,
              minWidth: share > 0 ? '0.375rem' : 0,
            }}
          >
            <Tip>
              {row.sessions_using} sessions · {row.detections} detections
            </Tip>
          </span>
        </div>
        <span className="w-10 text-right text-sm font-medium text-ink tabular-nums">
          {pct(row.share)}
        </span>
      </div>
    </div>
  )
}

// --- progression ------------------------------------------------------------

const ATTEMPT_LABEL: Record<AttemptCell['attempt'], string> = {
  '1': '1st try',
  '2': '2nd try',
  '3+': '3rd try +',
}

function Progression({ cells, k }: { cells: AttemptCell[]; k: number }) {
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
      {cells.map((cell) => (
        <div
          key={cell.attempt}
          data-attempt={cell.attempt}
          className="flex flex-col gap-3 rounded-lg border border-edge bg-surface-raised/40 p-4"
        >
          <span className="text-[0.7rem] font-semibold tracking-[0.16em] text-ink-muted uppercase">
            {ATTEMPT_LABEL[cell.attempt]}
          </span>
          {isSuppressed(cell) ? (
            <Hidden n={cell.n} k={k} compact unit="students" />
          ) : (
            <>
              <div className="flex items-baseline gap-2">
                <span className="text-2xl font-semibold text-ink tabular-nums">
                  {pct(cell.success_rate)}
                </span>
                <span className="text-xs text-ink-muted">success</span>
              </div>
              <div
                role="img"
                aria-label={`${ATTEMPT_LABEL[cell.attempt]}: ${pct(cell.success_rate)} success`}
                className="h-2 rounded-full bg-surface-raised"
              >
                <div
                  className="h-full rounded-full bg-viz-goal"
                  style={{ width: `${(cell.success_rate ?? 0) * 100}%` }}
                />
              </div>
              <p className="text-xs text-ink-muted tabular-nums">
                Mean finish {oneDp(cell.mean_final_escalation)} · {cell.n} games
                · {cell.students} students
              </p>
            </>
          )}
        </div>
      ))}
    </div>
  )
}
