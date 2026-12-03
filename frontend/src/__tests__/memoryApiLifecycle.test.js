import { afterEach, expect, it, vi } from 'vitest'
import { memoryService } from '../services/memoryService'
import {
  apiClient,
  clearStoredAuth,
  getStoredToken,
  getStoredUser,
  setStoredToken,
  setStoredUser,
} from '../services/apiClient'

afterEach(() => {
  vi.stubGlobal('sessionStorage', { removeItem: vi.fn() })
  vi.stubGlobal('localStorage', { removeItem: vi.fn() })
  clearStoredAuth()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

it('paginates map memories and includes the encoded map scope on every page', async () => {
  const get = vi
    .spyOn(apiClient, 'get')
    .mockResolvedValueOnce({
      ok: true,
      data: { total: 2, items: [{ id: 'a', map_id: 'x/y', is_active: 1 }] },
    })
    .mockResolvedValueOnce({ ok: true, data: { total: 2, items: [{ id: 'b', is_active: 0 }] } })
  expect(await memoryService.getMemories('map', 'x/y')).toEqual([
    { id: 'a', map_id: 'x/y', scope: 'map', kind: 'fact', is_active: true },
  ])
  expect(get.mock.calls.map((c) => c[0])).toEqual([
    '/api/memory?limit=100&map_id=x%2Fy',
    '/api/memory?limit=100&map_id=x%2Fy&offset=1',
  ])
})

it.each([
  ['getMemories', 'get', []],
  ['exportAllMemories', 'get', []],
  ['deleteMemory', 'delete', ['id']],
  ['toggleMemoryActive', 'patch', ['id', false]],
  ['updateMemoryContent', 'patch', ['id', 'Text']],
])('%s propagates the server failure', async (name, verb, args) => {
  vi.spyOn(apiClient, verb).mockResolvedValue({ ok: false, error: 'Service unavailable' })
  await expect(memoryService[name](...args)).rejects.toThrow('Service unavailable')
})

it('recovers tab credentials, handles unreadable user data and clears both storage keys', () => {
  const data = new Map([
    ['mindweave_access_token', 'cached'],
    ['mindweave_auth_user', 'not-json'],
  ])
  vi.stubGlobal('sessionStorage', {
    getItem: (k) => data.get(k),
    setItem: (k, v) => data.set(k, v),
    removeItem: (k) => data.delete(k),
  })
  expect(getStoredToken()).toBe('cached')
  expect(getStoredUser()).toBeNull()
  setStoredUser(null)
  setStoredToken(null)
  expect(data.size).toBe(0)
})

it('keeps requests usable when the browser disallows persistent storage', () => {
  const denied = () => {
    throw new Error('storage unavailable')
  }
  vi.spyOn(console, 'warn').mockImplementation(() => {})
  vi.stubGlobal('sessionStorage', { setItem: denied, removeItem: denied, getItem: denied })
  setStoredToken('token')
  setStoredUser({ id: 'member' })
  expect(getStoredToken()).toBe('token')
  clearStoredAuth()
  expect(getStoredToken()).toBeNull()
  expect(getStoredUser()).toBeNull()
})

it('decodes plain text and accepts empty deletion responses', async () => {
  vi.stubGlobal('sessionStorage', { getItem: () => null })
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(new Response('saved', { status: 200 }))
    .mockResolvedValueOnce(new Response(null, { status: 204 }))
  vi.stubGlobal('fetch', fetch)
  expect(await apiClient.patch('/resource', { label: 'title' })).toMatchObject({
    ok: true,
    data: { raw: 'saved' },
  })
  expect(await apiClient.delete('/resource')).toEqual({ ok: true, status: 204, data: null })
})
