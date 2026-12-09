import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import StatsDashboard from './StatsDashboard'
import { block, stats } from './fixtures'

afterEach(cleanup)

function renderAt(selected: string, s = stats()) {
  const onSelect = vi.fn()
  const view = render(
    <StatsDashboard stats={s} selected={selected} onSelect={onSelect} />,
  )
  return { ...view, onSelect }
}

describe('StatsDashboard', () => {
  it('shows the overall KPIs on the All tab', () => {
    renderAt('all')
    expect(screen.getByRole('tab', { name: 'All scenarios' })).toHaveProperty(
      'ariaSelected',
      'true',
    )
    expect(screen.getByText('67%')).toBeDefined() // 6 of 9 completed
    expect(screen.getByText('3:32')).toBeDefined() // median 212.4 s
    expect(screen.getByText('60% · 40%')).toBeDefined()
    expect(screen.getByText('of 9 completed games')).toBeDefined()
  })

  it('lists every scenario and locks the suppressed one', () => {
    const { container } = renderAt('all')
    expect(screen.getAllByText('Agitated Child').length).toBeGreaterThan(0)
    expect(screen.getAllByText('Leaving AMA').length).toBeGreaterThan(0)
    expect(
      container.querySelectorAll('[data-suppressed]').length,
    ).toBeGreaterThan(0)
    // No action chart on the All tab.
    expect(screen.queryByText('De-escalation moves')).toBeNull()
  })

  it('switches tabs through onSelect', () => {
    const { onSelect } = renderAt('all')
    fireEvent.click(screen.getByRole('tab', { name: 'Leaving AMA' }))
    expect(onSelect).toHaveBeenCalledWith('scenario_2')
  })

  it('shows action bars grouped by tone for one scenario', () => {
    const { container } = renderAt('scenario_1')
    expect(screen.getByText('De-escalation moves')).toBeDefined()
    const calm = container.querySelector('[data-action="Calm voice"]')!
    expect(calm.textContent).toContain('80%')
    expect(calm.textContent).toContain('−2')
    expect(
      container.querySelector('[data-action="Threaten restraint"]'),
    ).not.toBeNull()
  })

  it('replaces every number of a suppressed scenario with the lock note', () => {
    const { container } = renderAt('scenario_2')
    // Outcomes, escalation and actions each show the full note.
    expect(screen.getAllByText(/Fewer than 5 finished sessions/).length).toBe(3)
    expect(container.querySelector('[data-action]')).toBeNull()
    // The success-rate and median-time KPIs.
    expect(screen.getAllByText(/< 5 sessions/).length).toBe(2)
  })

  it('locks suppressed attempt buckets', () => {
    const { container } = renderAt('all')
    const second = container.querySelector('[data-attempt="2"]')!
    expect(second.querySelector('[data-suppressed]')).not.toBeNull()
    const first = container.querySelector('[data-attempt="1"]')!
    expect(first.textContent).toContain('50%')
  })

  it('handles a fully suppressed, empty overall block', () => {
    renderAt(
      'all',
      stats({
        overall: block({
          usage: {
            sessions: 0,
            students: 0,
            voice: 0,
            text: 0,
            in_progress: 0,
            never_connected: 0,
          },
          outcomes: { n: 0, suppressed: true },
        }),
      }),
    )
    expect(screen.getAllByText('0').length).toBe(2)
    expect(screen.getByText('—')).toBeDefined() // voice/text with no sessions
  })
})
