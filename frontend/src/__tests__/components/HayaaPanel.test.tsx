import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import HayaaPanel from '../../components/HayaaPanel'

vi.mock('../../api/client', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn() },
}))

import { api } from '../../api/client'
const mockApi = api as unknown as {
  get: ReturnType<typeof vi.fn>
  post: ReturnType<typeof vi.fn>
}

describe('HayaaPanel', () => {
  beforeEach(() => {
    mockApi.get.mockReset()
    mockApi.post.mockReset()
  })

  it('shows the overlap teaser in the unlinked state and handles clicks and 429', async () => {
    mockApi.get.mockResolvedValue({
      api_url: 'https://hayaa.test',
      auth_url: 'https://hayaa.test',
      configured: true,
      linked: false,
      device_label: 'Cleanplex dev',
      key_id: '',
      link: null,
      overlap: null,
    })
    render(<HayaaPanel />)
    const btn = await screen.findByText('See how many of your titles Hayaa already has')
    expect(screen.getByText('Sends only anonymous file fingerprints; Hayaa stores nothing.')).toBeTruthy()
    expect(mockApi.post).not.toHaveBeenCalled()

    mockApi.post.mockResolvedValueOnce({ checked: 50, known: 18, checked_at: 1700000000 })
    fireEvent.click(btn)
    expect(await screen.findByText(/Hayaa already has segments for 18 of your 50 scanned titles\./)).toBeTruthy()

    mockApi.post.mockRejectedValueOnce(new Error('429 {"detail":{"error":"rate_limited"}}'))
    fireEvent.click(screen.getByText('See how many of your titles Hayaa already has'))
    expect(await screen.findByText('Too many checks; please wait a minute and try again.')).toBeTruthy()
  })
})
