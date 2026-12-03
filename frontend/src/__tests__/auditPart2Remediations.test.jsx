// @vitest-environment jsdom

import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, cleanup, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { MindMapProvider } from '../context/MindMapContext'
import { EditorWorkspace } from '../components/canvas/EditorWorkspace'
import EditorPage from '../pages/EditorPage'
import DashboardPage from '../pages/DashboardPage'
import { GenerationProgressView } from '../components/generator/GenerationProgressView'
import { mindMapService } from '../services/mindMapService'

const mockNavigate = vi.fn()
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom')
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  }
})

vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 'user-1', email: 'tester@example.com' },
    logout: vi.fn(),
  }),
}))

// Lightweight interactive stub replacing @xyflow/react canvas in jsdom tests
vi.mock('../components/canvas/MindMapCanvas', () => ({
  MindMapCanvas: function MockMindMapCanvas({
    rawNodes = [],
    toastMessage = '',
    onNodePositionChange,
  }) {
    return (
      <div data-testid="mock-canvas">
        <div data-testid="canvas-nodes-count">{rawNodes.length}</div>
        {rawNodes.map((n) => (
          <div key={n.id} data-testid={`node-${n.id}`}>
            {n.label}
          </div>
        ))}
        {toastMessage && <div data-testid="canvas-toast">{toastMessage}</div>}
        <button
          type="button"
          onClick={() => onNodePositionChange?.(rawNodes[0]?.id || 'n1', 240, 320)}
        >
          Trigger Move
        </button>
      </div>
    )
  },
}))

const sampleNodes = [
  { id: 'n-root', label: 'Central Concept', node_type: 'root', pos_x: 100, pos_y: 100 },
  { id: 'n-child', label: 'Subtopic A', node_type: 'default', pos_x: 200, pos_y: 250 },
]
const sampleEdges = [
  { id: 'e-1', source_node_id: 'n-root', target_node_id: 'n-child', label: 'includes' },
]

describe('Part 2 Audit Remediations (Frontend)', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    mockNavigate.mockReset()
    if (typeof localStorage?.removeItem === 'function') {
      localStorage.removeItem('mindweave_bookmarked_ids')
    }
    vi.spyOn(mindMapService, 'getMaps').mockResolvedValue([])
    vi.spyOn(mindMapService, 'updateMap').mockResolvedValue({ id: 'map-1', title: 'Updated' })
    vi.spyOn(mindMapService, 'getSnapshots').mockResolvedValue([])
  })

  afterEach(() => {
    cleanup()
  })

  it('R27: real EditorWorkspace blocks updateMapGraph and shows toast when graph version is missing', async () => {
    vi.spyOn(mindMapService, 'getMapGraph').mockResolvedValueOnce({
      map_id: 'map-no-ver',
      nodes: sampleNodes,
      edges: sampleEdges,
    })
    const updateGraphSpy = vi.spyOn(mindMapService, 'updateMapGraph')
    const onBack = vi.fn()

    render(
      <MemoryRouter>
        <MindMapProvider>
          <EditorWorkspace
            mapId="map-no-ver"
            initialTitle="No Version Map"
            initialNodes={sampleNodes}
            initialEdges={sampleEdges}
            initialVersion={null}
            onBack={onBack}
          />
        </MindMapProvider>
      </MemoryRouter>,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Trigger Move' }))
    fireEvent.click(screen.getByRole('button', { name: 'Return to Dashboard' }))

    await waitFor(() => {
      expect(screen.getByTestId('canvas-toast').textContent).toContain(
        'Unable to determine graph version',
      )
    })
    expect(updateGraphSpy).not.toHaveBeenCalled()
    expect(onBack).not.toHaveBeenCalled()
  })

  it('R12: Back button awaits pending autosave flush and blocks navigation if save fails', async () => {
    let resolveSave
    const deferredSave = new Promise((resolve) => {
      resolveSave = resolve
    })
    const updateGraphSpy = vi
      .spyOn(mindMapService, 'updateMapGraph')
      .mockReturnValueOnce(deferredSave)
      .mockRejectedValueOnce(new Error('Network offline'))
    const onBack = vi.fn()

    const { unmount } = render(
      <MemoryRouter>
        <MindMapProvider>
          <EditorWorkspace
            mapId="map-r12"
            initialTitle="Flush Map"
            initialNodes={sampleNodes}
            initialEdges={sampleEdges}
            initialVersion={3}
            onBack={onBack}
          />
        </MindMapProvider>
      </MemoryRouter>,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Trigger Move' }))
    fireEvent.click(screen.getByRole('button', { name: 'Return to Dashboard' }))

    await waitFor(() => {
      expect(updateGraphSpy).toHaveBeenCalledTimes(1)
    })
    // Navigation must wait while flush is in flight
    expect(onBack).not.toHaveBeenCalled()

    resolveSave({ map_id: 'map-r12', version: 4 })
    await waitFor(() => {
      expect(onBack).toHaveBeenCalledTimes(1)
    })
    unmount()

    // Second check: save error keeps user inside EditorWorkspace
    const onBackFail = vi.fn()
    render(
      <MemoryRouter>
        <MindMapProvider>
          <EditorWorkspace
            mapId="map-r12-fail"
            initialTitle="Fail Flush Map"
            initialNodes={sampleNodes}
            initialEdges={sampleEdges}
            initialVersion={3}
            onBack={onBackFail}
          />
        </MindMapProvider>
      </MemoryRouter>,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Trigger Move' }))
    fireEvent.click(screen.getByRole('button', { name: 'Return to Dashboard' }))

    await waitFor(() => {
      expect(updateGraphSpy).toHaveBeenCalledTimes(2)
      expect(screen.getByTestId('canvas-toast').textContent).toContain('Unable to save')
    })
    expect(onBackFail).not.toHaveBeenCalled()
  })

  it('R11 & R19: EditorPage syncs mapVersion after regeneration and skips focus overwrite while dirty', async () => {
    const regeneratedNodes = [
      { id: 'n-root-new', label: 'Regenerated Root', node_type: 'root', pos_x: 100, pos_y: 100 },
    ]
    const getMapByIdSpy = vi
      .spyOn(mindMapService, 'getMapById')
      .mockResolvedValueOnce({
        id: 'map-r11',
        title: 'Initial Map',
        version: 2,
        latest_job_status: 'completed',
      })
      .mockResolvedValueOnce({
        id: 'map-r11',
        title: 'Initial Map',
        version: 3,
        latest_job_status: 'completed',
      })
      .mockResolvedValueOnce({
        id: 'map-r11',
        title: 'Initial Map',
        version: 5,
        latest_job_status: 'completed',
      })

    const getMapGraphSpy = vi
      .spyOn(mindMapService, 'getMapGraph')
      .mockResolvedValueOnce({
        map_id: 'map-r11',
        version: 2,
        nodes: sampleNodes,
        edges: sampleEdges,
      })
      .mockResolvedValueOnce({
        map_id: 'map-r11',
        version: 3,
        nodes: regeneratedNodes,
        edges: [],
      })

    vi.spyOn(mindMapService, 'regenerateMap').mockResolvedValueOnce({ job_id: 'job-r11' })
    vi.spyOn(mindMapService, 'pollJobStatus').mockResolvedValueOnce({
      id: 'job-r11',
      status: 'completed',
      progress_percent: 100,
    })
    const updateGraphSpy = vi
      .spyOn(mindMapService, 'updateMapGraph')
      .mockResolvedValueOnce({ map_id: 'map-r11', version: 4 })

    render(
      <MemoryRouter initialEntries={['/editor/map-r11']}>
        <MindMapProvider>
          <Routes>
            <Route path="/editor/:id" element={<EditorPage />} />
          </Routes>
        </MindMapProvider>
      </MemoryRouter>,
    )

    await waitFor(() => {
      expect(screen.getByText('Central Concept')).toBeDefined()
    })

    // Trigger regeneration from editor top bar
    fireEvent.click(screen.getByTitle('Regenerate whole map with AI'))
    const textarea = screen.getByPlaceholderText(/Expand on supply chain/i)
    fireEvent.change(textarea, { target: { value: 'Add deeper architecture examples' } })
    fireEvent.click(screen.getByRole('button', { name: 'Regenerate Graph' }))

    await waitFor(
      () => {
        expect(screen.getByText('Regenerated Root')).toBeDefined()
      },
      { timeout: 4000 },
    )

    // Focus revalidation when dirty must NOT overwrite local unsaved edits (R19 safety)
    fireEvent.click(screen.getByRole('button', { name: 'Trigger Move' }))
    fireEvent.focus(window)
    expect(getMapByIdSpy).toHaveBeenCalledTimes(2)
    expect(getMapGraphSpy).toHaveBeenCalledTimes(2)

    // Flushing edits sends expected_version: 3 (synced from regeneration completion, NOT stale 2)
    fireEvent.click(screen.getByRole('button', { name: 'Return to Dashboard' }))
    await waitFor(() => {
      expect(updateGraphSpy).toHaveBeenCalledWith(
        'map-r11',
        expect.objectContaining({ expected_version: 3 }),
      )
    })

    // Focus check after save cleanly sees latest version 5 from getMapById
    getMapGraphSpy.mockResolvedValueOnce({
      map_id: 'map-r11',
      version: 5,
      nodes: [{ id: 'n-remote', label: 'Remote Node v5', node_type: 'root', pos_x: 0, pos_y: 0 }],
      edges: [],
    })
    fireEvent.focus(window)
    await waitFor(() => {
      expect(screen.getByText('Remote Node v5')).toBeDefined()
    })
  })

  it('R18: DashboardPage supports offset pagination via Load more maps without duplicate IDs', async () => {
    const page1 = Array.from({ length: 20 }, (_, i) => ({
      id: `map-${i}`,
      title: `Mind Map ${i}`,
      lastEdited: 'just now',
      bookmarked: false,
      node_count: 3,
    }))
    const page2 = [
      // Include overlap map-19 to assert deduplication
      {
        id: 'map-19',
        title: 'Mind Map 19',
        lastEdited: 'just now',
        bookmarked: false,
        node_count: 3,
      },
      {
        id: 'map-20',
        title: 'Mind Map 20',
        lastEdited: 'just now',
        bookmarked: false,
        node_count: 4,
      },
      {
        id: 'map-21',
        title: 'Mind Map 21',
        lastEdited: 'just now',
        bookmarked: false,
        node_count: 5,
      },
    ]

    const getMapsSpy = vi
      .spyOn(mindMapService, 'getMaps')
      .mockImplementation(async ({ offset = 0 } = {}) => (offset === 0 ? page1 : page2))

    render(
      <MemoryRouter>
        <MindMapProvider>
          <DashboardPage />
        </MindMapProvider>
      </MemoryRouter>,
    )

    const loadMoreBtn = await screen.findByRole('button', { name: 'Load more maps' })
    expect(loadMoreBtn).toBeDefined()
    expect(getMapsSpy).toHaveBeenCalledWith({ limit: 20, offset: 0 })

    fireEvent.click(loadMoreBtn)

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Mind Map 21' })).toBeDefined()
    })
    expect(screen.getAllByRole('heading', { name: 'Mind Map 19' })).toHaveLength(1)
    expect(getMapsSpy).toHaveBeenCalledWith({ limit: 20, offset: 20 })
    expect(screen.queryByRole('button', { name: 'Load more maps' })).toBeNull()
  })

  it('Unified Cancel with confirmation calls cancelJob with delete_empty_draft=true for generation and false for regeneration', async () => {
    vi.spyOn(mindMapService, 'pollJobStatus').mockResolvedValue({
      id: 'job-gen-1',
      status: 'running',
      progress_percent: 45,
    })
    const cancelSpy = vi
      .spyOn(mindMapService, 'cancelJob')
      .mockResolvedValue({ status: 'failed', cancelled: true, deleted_draft: true })
    const onCancel = vi.fn()

    // 1. Initial Generation
    const { unmount } = render(
      <MemoryRouter>
        <GenerationProgressView
          mapId="map-gen-1"
          jobId="job-gen-1"
          isRegeneration={false}
          existingNodes={[]}
          onCancel={onCancel}
          fullPage={false}
        />
      </MemoryRouter>,
    )

    expect(screen.queryByText(/Stop waiting/i)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /Cancel generation/i }))
    expect(screen.getByRole('dialog')).toBeDefined()

    // Dismissing keeps user in progress view without server cancel
    fireEvent.click(screen.getByRole('button', { name: 'Keep generating' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(cancelSpy).not.toHaveBeenCalled()

    // Confirming triggers server-side cancel with delete_empty_draft: true
    fireEvent.click(screen.getByRole('button', { name: /Cancel generation/i }))
    fireEvent.click(screen.getByRole('button', { name: 'Confirm cancel' }))

    await waitFor(() => {
      expect(cancelSpy).toHaveBeenCalledWith('map-gen-1', 'job-gen-1', {
        delete_empty_draft: true,
      })
      expect(onCancel).toHaveBeenCalledTimes(1)
    })
    unmount()

    // 2. Regeneration
    cancelSpy.mockClear()
    const onRegenCancel = vi.fn()
    render(
      <MemoryRouter>
        <GenerationProgressView
          mapId="map-regen-1"
          jobId="job-regen-1"
          isRegeneration={true}
          existingNodes={sampleNodes}
          onCancel={onRegenCancel}
          fullPage={false}
        />
      </MemoryRouter>,
    )

    expect(screen.queryByText(/Stop waiting/i)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /Cancel regeneration/i }))
    expect(screen.getByRole('dialog')).toBeDefined()
    fireEvent.click(screen.getByRole('button', { name: 'Confirm cancel' }))

    await waitFor(() => {
      expect(cancelSpy).toHaveBeenCalledWith('map-regen-1', 'job-regen-1', {
        delete_empty_draft: false,
      })
      expect(onRegenCancel).toHaveBeenCalledTimes(1)
    })
  })
})
