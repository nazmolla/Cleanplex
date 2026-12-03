import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import HayaaBanner, {
  HAYAA_BANNER_KEY,
  HAYAA_BANNER_MILESTONE_KEY,
} from '../../components/HayaaBanner'

vi.mock('../../api/client', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn() },
}))

import { api } from '../../api/client'
const mockApi = api as unknown as {
  get: ReturnType<typeof vi.fn>
  post: ReturnType<typeof vi.fn>
}

const at = (path = '/') => render(<MemoryRouter initialEntries={[path]}><HayaaBanner /></MemoryRouter>)

describe('HayaaBanner', () => {
  beforeEach(() => {
    // This jsdom setup has no localStorage (opaque origin); give each test a fresh one.
    const store = new Map<string, string>()
    vi.stubGlobal('localStorage', {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => { store.set(k, v) },
      removeItem: (k: string) => { store.delete(k) },
      clear: () => store.clear(),
    })
    mockApi.get.mockReset()
    mockApi.post.mockReset()
  })

  it('invites an instance that is not signed in', async () => {
    mockApi.get.mockResolvedValue({ linked: false, scanned_titles: 0, overlap: null })
    at()
    expect(await screen.findByText('New: Hayaa community sync')).toBeTruthy()
    expect(screen.getByText('See how many of your titles Hayaa already has')).toBeTruthy()
    expect(screen.getByText('Sends only anonymous file fingerprints; Hayaa stores nothing.')).toBeTruthy()
    expect(mockApi.post).not.toHaveBeenCalled()
  })

  it('stays hidden once signed in', async () => {
    mockApi.get.mockResolvedValue({ linked: true, scanned_titles: 25 })
    at()
    await Promise.resolve(); await Promise.resolve()
    expect(screen.queryByText('New: Hayaa community sync')).toBeNull()
    expect(screen.queryByText(/You've scanned/)).toBeNull()
  })

  it('"Not now" hides the first banner without setting the milestone key', async () => {
    mockApi.get.mockResolvedValue({ linked: false, scanned_titles: 3 })
    at()
    fireEvent.click(await screen.findByText('Not now'))
    expect(screen.queryByText('New: Hayaa community sync')).toBeNull()
    expect(localStorage.getItem(HAYAA_BANNER_KEY)).toBe('1')
    expect(localStorage.getItem(HAYAA_BANNER_MILESTONE_KEY)).toBeNull()
  })

  it('stays hidden after first dismissal while under 10 scans', async () => {
    localStorage.setItem(HAYAA_BANNER_KEY, '1')
    mockApi.get.mockResolvedValue({ linked: false, scanned_titles: 9 })
    at()
    await Promise.resolve(); await Promise.resolve()
    expect(screen.queryByText('New: Hayaa community sync')).toBeNull()
    expect(screen.queryByText(/You've scanned/)).toBeNull()
  })

  it('shows once more at 10+ completed scans even after earlier dismissal', async () => {
    localStorage.setItem(HAYAA_BANNER_KEY, '1')
    mockApi.get.mockResolvedValue({ linked: false, scanned_titles: 15, overlap: null })
    at()
    expect(await screen.findByText("You've scanned 15 titles. Share them with Hayaa?")).toBeTruthy()
    expect(screen.getByText('See how many of your titles Hayaa already has')).toBeTruthy()

    fireEvent.click(screen.getByText('Not now'))
    expect(screen.queryByText(/You've scanned 15 titles/)).toBeNull()
    expect(localStorage.getItem(HAYAA_BANNER_MILESTONE_KEY)).toBe('1')
  })

  it('does not fetch status once both dismissals are set', () => {
    localStorage.setItem(HAYAA_BANNER_KEY, '1')
    localStorage.setItem(HAYAA_BANNER_MILESTONE_KEY, '1')
    at()
    expect(mockApi.get).not.toHaveBeenCalled()
  })

  it('is never shown on the Settings page, even at the milestone', async () => {
    localStorage.setItem(HAYAA_BANNER_KEY, '1')
    mockApi.get.mockResolvedValue({ linked: false, scanned_titles: 20 })
    at('/settings')
    await Promise.resolve(); await Promise.resolve()
    expect(screen.queryByText(/You've scanned/)).toBeNull()
    expect(screen.queryByText('New: Hayaa community sync')).toBeNull()
  })

  it('checks overlap only on click and displays result, empty state, and cached date', async () => {
    mockApi.get.mockResolvedValue({
      linked: false,
      scanned_titles: 12,
      overlap: { checked: 12, known: 5, checked_at: 1700000000 },
    })
    at()
    expect(await screen.findByText(/Hayaa already has segments for 5 of your 12 scanned titles\./)).toBeTruthy()
    expect(screen.getByText(/Checked /)).toBeTruthy()
    expect(mockApi.post).not.toHaveBeenCalled()

    mockApi.post.mockResolvedValueOnce({ checked: 20, known: 14, checked_at: 1700086400 })
    fireEvent.click(screen.getByText('See how many of your titles Hayaa already has'))
    expect(mockApi.post).toHaveBeenCalledWith('/api/hayaa/overlap')
    expect(await screen.findByText(/Hayaa already has segments for 14 of your 20 scanned titles\./)).toBeTruthy()

    mockApi.post.mockResolvedValueOnce({ checked: 0, known: 0, checked_at: null })
    fireEvent.click(screen.getByText('See how many of your titles Hayaa already has'))
    expect(await screen.findByText('Scan some titles first, then check again.')).toBeTruthy()
  })
})
