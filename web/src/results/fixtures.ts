import type { Block, Outcomes, ScenarioStats, Stats } from './types'

/** Server-shaped stats for tests (`api/aggregates.py`). */

export function outcomes(overrides: Partial<Outcomes> = {}): Outcomes {
  return {
    n: 10,
    suppressed: false,
    completed: 9,
    counts: {
      goal: 6,
      end_action: 0,
      timeout: 2,
      max: 1,
      abandoned: 1,
      other: 0,
    },
    success_rate: 6 / 9,
    median_duration_s: 212.4,
    mean_start_escalation: 7,
    mean_final_escalation: 2.25,
    mean_helpful: 3.1,
    mean_escalating: 0.8,
    ...overrides,
  }
}

export function block(overrides: Partial<Block> = {}): Block {
  return {
    usage: {
      sessions: 10,
      students: 7,
      voice: 6,
      text: 4,
      in_progress: 1,
      never_connected: 2,
    },
    outcomes: outcomes(),
    progression: [
      {
        attempt: '1',
        n: 7,
        suppressed: false,
        students: 7,
        success_rate: 0.5,
        mean_final_escalation: 3,
      },
      { attempt: '2', n: 2, suppressed: true },
      { attempt: '3+', n: 0, suppressed: true },
    ],
    ...overrides,
  }
}

export function scenarioStats(
  overrides: Partial<ScenarioStats> = {},
): ScenarioStats {
  return {
    ...block(),
    scenario_id: 'scenario_1',
    title: 'Agitated Child',
    max_escalation: 10,
    actions: {
      n: 10,
      suppressed: false,
      items: [
        {
          type: 'Calm voice',
          desc: 'Calm tone',
          point_change: -2,
          tone: 'helpful',
          detections: 12,
          sessions_using: 8,
          share: 0.8,
        },
        {
          type: 'Threaten restraint',
          desc: 'Threats',
          point_change: 3,
          tone: 'escalating',
          detections: 2,
          sessions_using: 2,
          share: 0.2,
        },
      ],
    },
    ...overrides,
  }
}

export function stats(overrides: Partial<Stats> = {}): Stats {
  return {
    generated_at: '2026-12-09T15:00:00+00:00',
    k: 5,
    overall: block(),
    scenarios: [
      scenarioStats(),
      scenarioStats({
        scenario_id: 'scenario_2',
        title: 'Leaving AMA',
        outcomes: { n: 3, suppressed: true },
        actions: { n: 3, suppressed: true },
      }),
    ],
    ...overrides,
  }
}
