// @vitest-environment jsdom

import React from 'react'
import { act, cleanup, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MindMapProvider, useMindMap } from '../context/MindMapContext'
import { mindMapService } from '../services/mindMapService'

vi.mock('../services/mindMapService', () => ({
  mindMapService: {
    getMaps: vi.fn(),
    searchMaps: vi.fn(),
    createMap: vi.fn(),
    updateMap: vi.fn(),
    deleteMap: vi.fn(),
    getSnapshots: vi.fn(),
    restoreSnapshot: vi.fn(),
  },
}))

beforeEach(() => {
  vi.resetAllMocks()
  const values = new Map()
  vi.stubGlobal('localStorage', {
    getItem: vi.fn((key) => values.get(key) ?? null),
    setItem: vi.fn((key, value) => values.set(key, String(value))),
  })
  mindMapService.getMaps.mockResolvedValue([])
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function openProvider() {
  const hook = renderHook(() => useMindMap(), { wrapper: MindMapProvider })
  await waitFor(() => expect(hook.result.current.loading).toBe(false))
  return hook.result
}

it('paginates without duplicating maps, persists bookmarks, and surfaces search failures', async () => {
  const ids = Array.from({ length: 20 }, (_, id) => ({ id: String(id), title: 'Map ' + id }))
  localStorage.setItem('mindweave_bookmarked_ids', '["0"]')
  mindMapService.getMaps
    .mockResolvedValueOnce(ids)
    .mockResolvedValueOnce([ids[0], { id: 'last', title: 'More' }])
  mindMapService.searchMaps
    .mockResolvedValueOnce([ids[0]])
    .mockRejectedValueOnce(new Error('Search offline'))
  const result = await openProvider()
  expect(result.current.maps[0].bookmarked).toBe(true)
  expect(result.current.hasMoreMaps).toBe(true)
  await act(async () => result.current.loadMoreMaps())
  expect(mindMapService.getMaps).toHaveBeenLastCalledWith({ limit: 20, offset: 20 })
  expect(result.current.maps.map((map) => map.id)).toEqual([...ids.map((map) => map.id), 'last'])
  await act(async () => expect(await result.current.loadMoreMaps()).toEqual([]))
  expect(mindMapService.getMaps).toHaveBeenCalledTimes(2)
  await act(async () => result.current.searchMindMaps('  trees ', 5))
  expect(mindMapService.searchMaps).toHaveBeenCalledWith('trees', 5)
  expect(result.current.searchResults[0].bookmarked).toBe(true)
  act(() => result.current.toggleBookmark('0'))
  act(() => result.current.toggleBookmark('last'))
  expect(JSON.parse(localStorage.getItem('mindweave_bookmarked_ids'))).toEqual(['last'])
  expect(result.current.maps[0].bookmarked).toBe(false)
  await act(async () => result.current.searchMindMaps('retry'))
  expect(result.current.searchError).toBe('Search offline')
  expect(result.current.searchResults).toEqual([])
  await act(async () => result.current.searchMindMaps('   '))
  expect(result.current.searchResults).toBeNull()
  expect(result.current.searchError).toBeNull()
})

it('propagates CRUD errors while synchronizing the active map on successful writes', async () => {
  const logError = vi.spyOn(console, 'error').mockImplementation(() => {})
  const map = { id: 'map', title: 'Trees' }
  const failure = new Error('Write unavailable')
  mindMapService.createMap.mockRejectedValueOnce(failure).mockResolvedValueOnce(map)
  mindMapService.updateMap
    .mockRejectedValueOnce(failure)
    .mockResolvedValueOnce({ title: 'Oak trees' })
  mindMapService.deleteMap.mockRejectedValueOnce(failure).mockResolvedValueOnce(undefined)
  const result = await openProvider()
  await act(async () =>
    expect(result.current.createMap({ title: map.title })).rejects.toBe(failure),
  )
  expect(result.current.error).toBe('Write unavailable')
  await act(async () => result.current.createMap({ title: map.title }))
  expect(result.current.activeMap).toEqual(map)
  await act(async () => expect(result.current.updateMap('map', {})).rejects.toBe(failure))
  await act(async () => result.current.updateMap('map', { title: 'Oak trees' }))
  expect(result.current.maps).toEqual([{ id: 'map', title: 'Oak trees' }])
  expect(result.current.activeMap.title).toBe('Oak trees')
  await act(async () => expect(result.current.deleteMap('map')).rejects.toBe(failure))
  expect(result.current.activeMap).toBeTruthy()
  await act(async () => result.current.deleteMap('map'))
  expect(result.current.maps).toEqual([])
  expect(result.current.activeMap).toBeNull()
  expect(logError).toHaveBeenCalledTimes(2)
})

it('loads and restores versions and recovers from malformed local bookmarks and read errors', async () => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  localStorage.setItem('mindweave_bookmarked_ids', '{ invalid')
  mindMapService.getMaps.mockRejectedValueOnce(new Error('Directory unavailable'))
  const result = await openProvider()
  expect(result.current.error).toBe('Directory unavailable')
  const snapshot = { id: 'v1', snapshot_data: { nodes: [{ id: 'root' }], edges: [] } }
  mindMapService.getSnapshots
    .mockResolvedValueOnce([snapshot])
    .mockRejectedValueOnce(new Error('History unavailable'))
  mindMapService.restoreSnapshot.mockResolvedValueOnce(snapshot).mockResolvedValueOnce({})
  await act(async () => result.current.loadSnapshots('map'))
  expect(result.current.snapshots).toEqual([snapshot])
  expect(await result.current.restoreSnapshot('map', 'v1')).toEqual(snapshot.snapshot_data)
  expect(await result.current.restoreSnapshot('map', 'legacy')).toEqual({ nodes: [], edges: [] })
  await act(async () => result.current.loadSnapshots('map'))
  expect(result.current.snapshots).toEqual([])
  expect(result.current.snapshotsLoading).toBe(false)
  localStorage.setItem.mockImplementation(() => {
    throw new Error('Storage unavailable')
  })
  act(() => result.current.toggleBookmark('map'))
  expect(result.current.error).toBe('Directory unavailable')
})
