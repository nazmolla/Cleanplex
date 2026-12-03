import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import HayaaSync from '../../components/HayaaSync'

vi.mock('../../api/client', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn() },
}))

import { api } from '../../api/client'
const mockApi = api as unknown as { get: ReturnType<typeof vi.fn> }

const baseSync = {
  running: false, phase: '', auto_sync: false, interval_h: 6, preset: 'balanced',
  preset_auto_switched: false, last_sync: 1, paused_until: null,
  quota: { pushes: 0, pulls: 0, pushes_limit: 20, pulls_limit: 60 },
  last_result: {
    pushed: 1, retracted: 0, described: 0, pulled: 3, changed: 1,
    skipped_quota: false, error: '', deferred: { budget: 2, prove_possession: 1 },
  },
  held: 0,
  verify_pending: 0,
}

describe('HayaaSync', () => {
  beforeEach(() => {
    mockApi.get.mockReset()
  })

  it('says why Hayaa held titles back', async () => {
    mockApi.get.mockImplementation((path: string) => Promise.resolve(
      path === '/api/hayaa/sync' ? baseSync
        : path === '/api/hayaa/progress' ? { progress: null }
          : { held: [], community_false_positives: [] },
    ))
    render(<HayaaSync />)
    expect(await screen.findByText(/held back: 2 today's viewing allowance is used up, 1 file check sent/))
      .toBeTruthy()
  })

  it('shows progress bars and remaining days/titles when not yet eligible', async () => {
    mockApi.get.mockImplementation((path: string) => Promise.resolve(
      path === '/api/hayaa/sync' ? baseSync
        : path === '/api/hayaa/progress' ? {
          progress: {
            eligible: false,
            account_days: 5,
            min_days: 14,
            days_left: 9,
            titles_shared: 10,
            min_titles: 25,
            titles_left: 15,
          },
        }
          : { held: [], community_false_positives: [] },
    ))
    render(<HayaaSync />)
    expect(await screen.findByText(
      'Segments from other servers start arriving after 14 days and 25 shared titles: 9 days and 15 titles to go.',
    )).toBeTruthy()
    const bars = screen.getAllByRole('progressbar')
    expect(bars).toHaveLength(2)
    expect(bars[0]).toHaveAttribute('aria-valuenow', '5')
    expect(bars[0]).toHaveAttribute('aria-valuemax', '14')
    expect(bars[1]).toHaveAttribute('aria-valuenow', '10')
    expect(bars[1]).toHaveAttribute('aria-valuemax', '25')
  })

  it('shows a short receiving line when eligible', async () => {
    mockApi.get.mockImplementation((path: string) => Promise.resolve(
      path === '/api/hayaa/sync' ? baseSync
        : path === '/api/hayaa/progress' ? {
          progress: {
            eligible: true,
            account_days: 20,
            min_days: 14,
            days_left: 0,
            titles_shared: 40,
            min_titles: 25,
            titles_left: 0,
          },
        }
          : { held: [], community_false_positives: [] },
    ))
    render(<HayaaSync />)
    expect(await screen.findByText('Receiving segments from Hayaa')).toBeTruthy()
    expect(screen.queryByRole('progressbar')).toBeNull()
  })

  it('hides the progress block without breaking the panel when progress fails', async () => {
    mockApi.get.mockImplementation((path: string) => {
      if (path === '/api/hayaa/progress') return Promise.reject(new Error('503 unavailable'))
      if (path === '/api/hayaa/sync') return Promise.resolve(baseSync)
      return Promise.resolve({ held: [], community_false_positives: [] })
    })
    render(<HayaaSync />)
    expect(await screen.findByText('Sync with Hayaa')).toBeTruthy()
    expect(screen.queryByRole('progressbar')).toBeNull()
    expect(screen.queryByText('Receiving segments from Hayaa')).toBeNull()
  })
})
