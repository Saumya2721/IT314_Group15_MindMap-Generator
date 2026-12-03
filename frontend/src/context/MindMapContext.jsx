import React, { createContext, useContext, useState, useEffect, useCallback } from 'react'
import { mindMapService } from '../services/mindMapService.js'

const MindMapContext = createContext(null)
const BOOKMARKS_STORAGE_KEY = 'mindweave_bookmarked_ids'

function getStoredBookmarks() {
  try {
    const raw = localStorage.getItem(BOOKMARKS_STORAGE_KEY)
    return raw ? JSON.parse(raw) : []
  } catch {
    return []
  }
}

function setStoredBookmarks(ids) {
  try {
    localStorage.setItem(BOOKMARKS_STORAGE_KEY, JSON.stringify(ids))
  } catch {
    // ignore
  }
}

export function MindMapProvider({ children }) {
  const [maps, setMaps] = useState([])
  const [activeMap, setActiveMap] = useState(null)
  const [, setBookmarkedIds] = useState(getStoredBookmarks)
  const [draftMap, setDraftMap] = useState({
    title: '',
    topic: '',
    thoughts: '',
    detailLevel: 'overview',
    purpose: 'general',
    files: [],
    filePreviews: [],
    seedUrl: '',
    seed_url: '',
  })
  const [snapshots, setSnapshots] = useState([])
  const [snapshotsLoading, setSnapshotsLoading] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)
  const [searchQuery, setSearchQuery] = useState('')
  const [searchResults, setSearchResults] = useState(null)
  const [searchLoading, setSearchLoading] = useState(false)
  const [searchError, setSearchError] = useState(null)

  const MAPS_PAGE_SIZE = 20
  const [hasMoreMaps, setHasMoreMaps] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)

  const fetchMaps = useCallback(
    async ({ limit = MAPS_PAGE_SIZE, offset = 0, append = false } = {}) => {
      if (append) {
        setLoadingMore(true)
      } else {
        setLoading(true)
      }
      setError(null)
      try {
        const data = await mindMapService.getMaps({ limit, offset })
        const currentBookmarks = new Set(getStoredBookmarks())
        const mapped = data.map((m) => ({
          ...m,
          bookmarked: currentBookmarks.has(m.id),
        }))
        setHasMoreMaps(data.length >= limit)
        if (append) {
          setMaps((prev) => {
            const seen = new Set(prev.map((m) => m.id))
            const additions = mapped.filter((m) => !seen.has(m.id))
            return [...prev, ...additions]
          })
        } else {
          setMaps(mapped)
        }
        return mapped
      } catch (err) {
        setError(err.message || 'Failed to load maps')
        return []
      } finally {
        if (append) {
          setLoadingMore(false)
        } else {
          setLoading(false)
        }
      }
    },
    [],
  )

  const loadMoreMaps = useCallback(async () => {
    if (loading || loadingMore || !hasMoreMaps) {
      return []
    }
    return fetchMaps({ limit: MAPS_PAGE_SIZE, offset: maps.length, append: true })
  }, [fetchMaps, hasMoreMaps, loading, loadingMore, maps.length])

  const searchMindMaps = useCallback(async (q, limit = 20) => {
    const trimmed = (q || '').trim()
    if (!trimmed) {
      setSearchResults(null)
      setSearchLoading(false)
      setSearchError(null)
      return []
    }
    setSearchLoading(true)
    setSearchError(null)
    try {
      const data = await mindMapService.searchMaps(trimmed, limit)
      const mapped = data.map((m) => ({
        ...m,
        bookmarked: getStoredBookmarks().includes(m.id),
      }))
      setSearchResults(mapped)
      return mapped
    } catch (err) {
      setSearchError(err.message || 'Failed to search mind maps')
      setSearchResults([])
      return []
    } finally {
      setSearchLoading(false)
    }
  }, [])

  const createMap = async (data) => {
    setLoading(true)
    setError(null)
    try {
      const newMap = await mindMapService.createMap(data)
      setMaps((prev) => [newMap, ...prev])
      setActiveMap(newMap)
      return newMap
    } catch (err) {
      setError(err.message || 'Failed to create map')
      throw err
    } finally {
      setLoading(false)
    }
  }

  const updateMap = async (id, updates) => {
    try {
      const updated = await mindMapService.updateMap(id, updates)
      setMaps((prev) => prev.map((m) => (m.id === id ? { ...m, ...updated } : m)))
      if (activeMap?.id === id) {
        setActiveMap((prev) => ({ ...prev, ...updated }))
      }
      return updated
    } catch (err) {
      console.error('Failed to update map:', err)
      throw err
    }
  }

  const deleteMap = async (id) => {
    try {
      await mindMapService.deleteMap(id)
      setMaps((prev) => prev.filter((m) => m.id !== id))
      if (activeMap?.id === id) {
        setActiveMap(null)
      }
    } catch (err) {
      console.error('Failed to delete map:', err)
      throw err
    }
  }

  const toggleBookmark = (id) => {
    setBookmarkedIds((prev) => {
      const isBookmarked = !prev.includes(id)
      const next = isBookmarked ? [...prev, id] : prev.filter((x) => x !== id)
      setStoredBookmarks(next)
      setMaps((mList) => mList.map((m) => (m.id === id ? { ...m, bookmarked: isBookmarked } : m)))
      setSearchResults((sList) =>
        sList ? sList.map((m) => (m.id === id ? { ...m, bookmarked: isBookmarked } : m)) : sList,
      )
      return next
    })
  }

  // ------------------------------------------------------------------
  // Version History / Snapshots (US-04 / S2-FE7)
  // ------------------------------------------------------------------

  const loadSnapshots = useCallback(async (mapId) => {
    setSnapshotsLoading(true)
    try {
      const data = await mindMapService.getSnapshots(mapId)
      setSnapshots(data)
      return data
    } catch (err) {
      console.error('Failed to load snapshots:', err)
      setSnapshots([])
      return []
    } finally {
      setSnapshotsLoading(false)
    }
  }, [])

  const restoreSnapshot = useCallback(async (mapId, snapshotId) => {
    const restored = await mindMapService.restoreSnapshot(mapId, snapshotId)
    return restored.snapshot_data || { nodes: [], edges: [] }
  }, [])

  useEffect(() => {
    fetchMaps()
  }, [fetchMaps])

  return (
    <MindMapContext.Provider
      value={{
        maps,
        hasMoreMaps,
        loadingMore,
        activeMap,
        draftMap,
        setDraftMap,
        loading,
        error,
        fetchMaps,
        loadMoreMaps,
        createMap,
        updateMap,
        deleteMap,
        toggleBookmark,
        setActiveMap,
        snapshots,
        snapshotsLoading,
        loadSnapshots,
        restoreSnapshot,
        searchQuery,
        setSearchQuery,
        searchResults,
        searchLoading,
        searchError,
        searchMindMaps,
      }}
    >
      {children}
    </MindMapContext.Provider>
  )
}

export function useMindMap() {
  const context = useContext(MindMapContext)
  if (!context) {
    throw new Error('useMindMap must be used within a MindMapProvider')
  }
  return context
}
