import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { UsersPanel } from '../../pages/Users'

vi.mock('../../api/client', () => ({
  api: { get: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))
vi.mock('../../api/events', () => ({ useLiveRefresh: vi.fn() }))
vi.mock('../../components/CategoryMatrix', () => ({ default: () => null }))

import { api } from '../../api/client'
const mockApi = api as {
  get: ReturnType<typeof vi.fn>
  put: ReturnType<typeof vi.fn>
}

beforeEach(() => {
  vi.clearAllMocks()
  mockApi.get.mockResolvedValue({
    users: [{ username: 'alice', thumb: '', enabled: true, profile: 'adults' }],
  })
  mockApi.put.mockResolvedValue({ ok: true })
})

describe('Users profile picker', () => {
  it('lists the profiles in order and calls the profile endpoint', async () => {
    render(<UsersPanel />)
    await screen.findByText('alice')

    const select = screen.getByRole('combobox') as HTMLSelectElement
    expect(Array.from(select.options).map(option => option.textContent))
      .toEqual(['Adults', 'Teens', 'Kids', 'Custom'])

    fireEvent.change(select, { target: { value: 'kids' } })
    await waitFor(() => expect(mockApi.put)
      .toHaveBeenCalledWith('/api/users/alice/profile', { profile: 'kids' }))
  })
})
