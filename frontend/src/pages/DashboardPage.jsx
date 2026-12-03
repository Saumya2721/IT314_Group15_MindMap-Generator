import React, { useState, useMemo, useEffect, useRef } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useMindMap } from '../context/MindMapContext'
import { useAuth } from '../context/AuthContext'
import { AppHeader } from '../components/layout/AppHeader'
import { AppFooter } from '../components/layout/AppFooter'
import { MindMapCard } from '../components/dashboard/MindMapCard'
import { DashboardSearchSkeleton } from '../components/dashboard/DashboardSearchSkeleton'
import './DashboardPage.css'

/**
 * DashboardPage — MindWeave dashboard (Screen 2).
 *
 * S2-FE5 / US-08: the search input now performs a 300ms-debounced call to the
 * server-backed ``GET /api/maps?q=`` endpoint instead of filtering locally.
 * States handled:
 *   - loading skeleton while search results stream in,
 *   - empty state ("No matching mind maps" / "No mind maps found"),
 *   - error banner when the server search fails.
 */
export default function DashboardPage() {
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const isArchive = searchParams.get('view') === 'archive'

  const {
    maps,
    hasMoreMaps,
    loadingMore,
    loading,
    error,
    fetchMaps,
    loadMoreMaps,
    deleteMap,
    toggleBookmark,
    searchResults,
    searchLoading,
    searchError,
    searchMindMaps,
  } = useMindMap()
  const { user } = useAuth()

  const debounceRef = useRef(null)
  const [searchQuery, setSearchQuery] = useState('')
  const [debouncedQuery, setDebouncedQuery] = useState('')

  // Always refresh user's live maps on mounting the dashboard
  useEffect(() => {
    fetchMaps()
  }, [fetchMaps])

  // 300ms debounce for server-backed search
  useEffect(() => {
    if (debounceRef.current) clearTimeout(debounceRef.current)
    debounceRef.current = setTimeout(() => setDebouncedQuery(searchQuery), 300)
    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current)
    }
  }, [searchQuery])

  // Server-backed search on debounced query change. An empty query clears
  // searchResults (via searchMindMaps) so the dashboard returns to the full list.
  useEffect(() => {
    void searchMindMaps(debouncedQuery)
  }, [debouncedQuery, searchMindMaps])

  // Auto-refresh maps periodically if any map is currently generating in background
  useEffect(() => {
    const hasGeneratingMap = maps.some(
      (m) => m.latest_job_status === 'running' || m.latest_job_status === 'pending',
    )
    if (!hasGeneratingMap) return

    const interval = setInterval(() => {
      fetchMaps()
    }, 3500)

    return () => clearInterval(interval)
  }, [maps, fetchMaps])

  const [sortBy, setSortBy] = useState('recent') // 'recent' | 'title' | 'nodes'
  const [actionError, setActionError] = useState('')

  // Count unarchived vs bookmarked/archived maps
  const activeMapsCount = useMemo(() => {
    return maps.filter((m) => !m.bookmarked).length
  }, [maps])

  const bookmarkedCount = useMemo(() => {
    return maps.filter((m) => Boolean(m.bookmarked)).length
  }, [maps])

  // Determine which list to render: server search results or full maps list
  const isSearching = searchResults !== null && debouncedQuery.trim()

  // Filter out orphaned empty drafts (that are not actively generating)
  const sourceMaps = useMemo(() => {
    let baseMaps = isSearching ? searchResults || [] : maps
    if (isArchive) {
      baseMaps = baseMaps.filter((m) => Boolean(m.bookmarked))
    } else {
      baseMaps = baseMaps.filter((m) => !m.bookmarked)
    }
    return baseMaps.filter((m) => {
      const isGenerating = m.latest_job_status === 'running' || m.latest_job_status === 'pending'
      const hasNodes = (Number(m.node_count) || 0) > 0
      return hasNodes || isGenerating
    })
  }, [maps, searchResults, isSearching, isArchive])

  // Sort maps
  const filteredAndSortedMaps = useMemo(() => {
    const result = [...sourceMaps]

    if (sortBy === 'title') {
      result.sort((a, b) => (a.title || '').localeCompare(b.title || ''))
    }
    // 'recent' keeps server order (already sorted by updated_at DESC)

    return result
  }, [sourceMaps, sortBy])

  const isSearchLoading = debouncedQuery.trim() ? searchLoading : false

  const bannerError = (debouncedQuery.trim() ? searchError : null) || actionError || error

  // Navigate to editor for completed/branch/chat maps OR to generating page for active full synthesis
  const handleCardClick = (id, map) => {
    const isActiveJob = map?.latest_job_status === 'running' || map?.latest_job_status === 'pending'
    const isFullSynthesisJob =
      map?.latest_job_type === 'generate' || map?.latest_job_type === 'regenerate_full'
    const hasNoTypeHint = !map?.latest_job_type

    if (isActiveJob && (isFullSynthesisJob || hasNoTypeHint)) {
      navigate('/generating', {
        state: {
          mapId: id,
          jobId: map.latest_job_id,
          isRegeneration: map?.latest_job_type === 'regenerate_full',
          title: map.title,
          topic: map.title,
        },
      })
    } else {
      navigate(`/editor/${id}`)
    }
  }

  // Navigate to create page
  const handleCreateNewMap = () => {
    navigate('/create')
  }

  // Handle map deletion with user confirmation
  const handleDeleteMap = async (id, title) => {
    const confirmed = window.confirm(
      `Are you sure you want to permanently delete "${title || 'this mind map'}"? All nodes and generated branches will be removed.`,
    )
    if (!confirmed) return

    try {
      await deleteMap(id)
    } catch (err) {
      setActionError(err.message || 'Failed to delete mind map')
      setTimeout(() => setActionError(''), 4000)
    }
  }

  return (
    <div className="dashboard-layout">
      {/* Top Refined Header */}
      <AppHeader />

      {/* Main Workspace Body */}
      <main className="dashboard-main">
        {/* Error notification banner */}
        {bannerError && (
          <div
            style={{
              padding: '12px 16px',
              marginBottom: '20px',
              backgroundColor: '#fed7d7',
              color: '#9b2c2c',
              borderRadius: '6px',
              display: 'flex',
              alignItems: 'center',
              gap: '8px',
            }}
          >
            <span className="material-symbols-outlined" style={{ fontSize: '18px' }}>
              error
            </span>
            <span>{bannerError}</span>
          </div>
        )}

        {/* Hero Section: Editorial Welcome & Actions */}
        <section className="dashboard-hero">
          <div className="hero-left">
            <h1 className="hero-heading">Good to see you{user?.name ? `, ${user.name}` : ''}.</h1>
            <p className="hero-subheading">Give your ideas somewhere to go.</p>
          </div>

          <div className="hero-actions">
            {/* Search Input Field */}
            <div className="search-wrapper">
              <span className="material-symbols-outlined search-icon">search</span>
              <input
                type="text"
                className="search-input"
                placeholder="Search maps..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
              />
              {searchQuery && (
                <button
                  type="button"
                  className="search-clear-btn"
                  onClick={() => setSearchQuery('')}
                  aria-label="Clear search"
                >
                  <span className="material-symbols-outlined" style={{ fontSize: '16px' }}>
                    close
                  </span>
                </button>
              )}
              {isSearchLoading && (
                <span
                  className="material-symbols-outlined step-spin-icon"
                  style={{ fontSize: '18px', color: 'var(--primary)' }}
                >
                  sync
                </span>
              )}
            </div>

            {/* Primary 'New mind map' CTA button */}
            <button type="button" className="btn-new-mind-map" onClick={handleCreateNewMap}>
              <span className="material-symbols-outlined" style={{ fontSize: '18px' }}>
                add
              </span>
              <span>New mind map</span>
            </button>
          </div>
        </section>

        {/* Section Header: Recent Maps & Sorting Control */}
        <section className="dashboard-section-header">
          <div className="section-titles">
            <h2 className="section-heading">{isArchive ? 'Archived maps' : 'Recent maps'}</h2>
            <span className="section-tagline">
              {isArchive
                ? 'Your bookmarked and saved knowledge repositories'
                : 'Curated thought records'}
            </span>
          </div>

          <div className="dashboard-controls-right">
            {/* View switcher tabs: All Maps vs Archive */}
            <div className="dashboard-view-tabs" role="tablist">
              <button
                type="button"
                className={`dashboard-tab-btn ${!isArchive ? 'active' : ''}`}
                onClick={() => setSearchParams({})}
                role="tab"
                aria-selected={!isArchive}
              >
                <span>All Maps</span>
                <span className="dashboard-tab-badge">{activeMapsCount}</span>
              </button>
              <button
                type="button"
                className={`dashboard-tab-btn ${isArchive ? 'active' : ''}`}
                onClick={() => setSearchParams({ view: 'archive' })}
                role="tab"
                aria-selected={isArchive}
              >
                <span>Archive</span>
                <span className="dashboard-tab-badge">{bookmarkedCount}</span>
              </button>
            </div>

            <div className="sort-control">
              <select
                className="sort-select"
                value={sortBy}
                onChange={(e) => setSortBy(e.target.value)}
                aria-label="Sort mind maps"
              >
                <option value="recent">Sort by last edited</option>
                <option value="title">Sort by title</option>
              </select>
              <span className="material-symbols-outlined sort-icon">expand_more</span>
            </div>
          </div>
        </section>

        {/* Loading Spinner */}
        {loading && maps.length === 0 && (
          <div style={{ textAlign: 'center', padding: '60px 0', color: 'var(--outline)' }}>
            <span className="material-symbols-outlined step-spin-icon" style={{ fontSize: '32px' }}>
              sync
            </span>
            <p style={{ marginTop: '12px' }}>Retrieving your cognitive workspaces...</p>
          </div>
        )}

        {/* Mind Maps Grid */}
        {filteredAndSortedMaps.length > 0 ? (
          <>
            <section className="maps-grid">
              {filteredAndSortedMaps.map((map) => (
                <MindMapCard
                  key={map.id}
                  map={map}
                  onClick={handleCardClick}
                  onToggleBookmark={toggleBookmark}
                  onDelete={handleDeleteMap}
                />
              ))}
            </section>
            {hasMoreMaps && !isSearching && !isArchive && (
              <div
                className="dashboard-load-more"
                style={{ display: 'flex', justifyContent: 'center', marginTop: '1.5rem' }}
              >
                <button
                  type="button"
                  className="btn-view-all-maps"
                  disabled={loadingMore}
                  onClick={() => void loadMoreMaps()}
                >
                  {loadingMore ? 'Loading more maps...' : 'Load more maps'}
                </button>
              </div>
            )}
          </>
        ) : isArchive ? (
          <div className="dashboard-archive-empty">
            <span className="material-symbols-outlined empty-archive-icon">bookmark_border</span>
            <h3 className="empty-archive-title">Your Archive is empty</h3>
            <p className="empty-archive-desc">
              Save any mind map to your archive by clicking the bookmark icon on its card for quick
              access anytime.
            </p>
            <button type="button" className="btn-view-all-maps" onClick={() => setSearchParams({})}>
              View All Maps
            </button>
          </div>
        ) : (
          <DashboardSearchSkeleton
            showingSkeleton={isSearchLoading && filteredAndSortedMaps.length === 0}
            searchQuery={debouncedQuery}
            maps={filteredAndSortedMaps}
            onCreateNewMap={handleCreateNewMap}
          />
        )}
      </main>

      {/* Shared Footer */}
      <AppFooter />
    </div>
  )
}
