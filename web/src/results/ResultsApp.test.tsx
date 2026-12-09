import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import ResultsApp from './ResultsApp'
import { stats } from './fixtures'

vi.mock('./api', async (importOriginal) => {
  const real = await importOriginal<typeof import('./api')>()
  return {
    ...real,
    login: vi.fn(),
    getStats: vi.fn(),
    getFeed: vi.fn(),
  }
})
import { Unauthorized, getFeed, getStats, login } from './api'

const NOW = new Date()
const minutesAgo = (m: number) =>
  new Date(NOW.getTime() - m * 60_000).toISOString()

beforeEach(() => {
  sessionStorage.clear()
  window.location.hash = '#/results'
  vi.mocked(getStats).mockResolvedValue(stats())
  vi.mocked(getFeed).mockResolvedValue({
    items: [
      { scenario_title: 'Agitated Child', ended_at: minutesAgo(1) },
      { scenario_title: 'Leaving AMA', ended_at: minutesAgo(2) },
    ],
    next_before: null,
  })
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('ResultsApp', () => {
  it('shows the login form without a token, and the dashboard after signing in', async () => {
    vi.mocked(login).mockResolvedValue('tok-1')
    render(<ResultsApp />)
    expect(screen.getByLabelText('Password')).toBeDefined()
    expect(getStats).not.toHaveBeenCalled()

    fireEvent.change(screen.getByLabelText('Password'), {
      target: { value: 'local' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByText('How sessions ended')).toBeDefined()
    expect(login).toHaveBeenCalledWith('local')
    expect(getStats).toHaveBeenCalledWith('tok-1')
    expect(getFeed).toHaveBeenCalledWith('tok-1', null)
    expect(sessionStorage.getItem('bridge.adminToken')).toBe('tok-1')
  })

  it('shows a wrong password inline', async () => {
    vi.mocked(login).mockRejectedValue(new Unauthorized('Wrong password.'))
    render(<ResultsApp />)
    fireEvent.change(screen.getByLabelText('Password'), {
      target: { value: 'nope' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect((await screen.findByRole('alert')).textContent).toBe(
      'Wrong password.',
    )
  })

  it('drops the token and returns to login on a 401', async () => {
    sessionStorage.setItem('bridge.adminToken', 'stale')
    vi.mocked(getStats).mockRejectedValue(new Unauthorized())
    render(<ResultsApp />)
    expect(await screen.findByLabelText('Password')).toBeDefined()
    expect(screen.getByText(/sign-in has expired/)).toBeDefined()
    expect(sessionStorage.getItem('bridge.adminToken')).toBeNull()
  })

  it('lists completed games with scenario and time only', async () => {
    sessionStorage.setItem('bridge.adminToken', 'tok-1')
    const { container } = render(<ResultsApp />)
    await screen.findByText('Recently completed')
    await screen.findByText('Today')
    const rows = container.querySelectorAll('[data-feed-item]')
    expect(rows.length).toBe(2)
    expect(rows[0].textContent).toContain('Agitated Child completed')
  })

  it('pages the feed with the server cursor', async () => {
    sessionStorage.setItem('bridge.adminToken', 'tok-1')
    vi.mocked(getFeed)
      .mockResolvedValueOnce({
        items: [{ scenario_title: 'Agitated Child', ended_at: minutesAgo(1) }],
        next_before: 'cursor-1',
      })
      .mockResolvedValueOnce({
        items: [{ scenario_title: 'Leaving AMA', ended_at: minutesAgo(5) }],
        next_before: null,
      })
    const { container } = render(<ResultsApp />)
    fireEvent.click(await screen.findByRole('button', { name: 'Load more' }))
    await screen.findByText('Leaving AMA', { exact: false, selector: 'li *' })
    expect(getFeed).toHaveBeenLastCalledWith('tok-1', 'cursor-1')
    expect(container.querySelectorAll('[data-feed-item]').length).toBe(2)
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull()
  })

  it('refetches stats and the feed on Refresh', async () => {
    sessionStorage.setItem('bridge.adminToken', 'tok-1')
    render(<ResultsApp />)
    await screen.findByText('How sessions ended')
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }))
    await vi.waitFor(() => expect(getStats).toHaveBeenCalledTimes(2))
    await vi.waitFor(() => expect(getFeed).toHaveBeenCalledTimes(2))
  })
})
