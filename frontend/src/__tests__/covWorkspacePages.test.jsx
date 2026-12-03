// @vitest-environment jsdom
import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act, cleanup } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'

import { AuthProvider } from '../context/AuthContext'
import { MindMapProvider, useMindMap } from '../context/MindMapContext'
import { authService } from '../services/authService'
import { mindMapService } from '../services/mindMapService'
import * as exportSvc from '../services/exportService'

import { DashboardSearchSkeleton } from '../components/dashboard/DashboardSearchSkeleton'
import { MindMapCard } from '../components/dashboard/MindMapCard'
import DashboardPage from '../pages/DashboardPage'
import CreateMapPage from '../pages/CreateMapPage'
import EditorPage from '../pages/EditorPage'
import { GenerationProgressView } from '../components/generator/GenerationProgressView'
import { EditorWorkspace } from '../components/canvas/EditorWorkspace'

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class ResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
}

// Keep MindMapCanvas lightweight here while exposing its interactive callbacks for EditorWorkspace coverage
vi.mock('../components/canvas/MindMapCanvas', () => ({
  MindMapCanvas: function StubCanvas(props) {
    if (props.flowApiRef && !props.flowApiRef.current) {
      props.flowApiRef.current = {
        setCenter: vi.fn(),
        getViewport: () => ({ x: 0, y: 0, zoom: 1 }),
        fitAllNodes: vi.fn(),
      }
    }
    return (
      <div data-testid="stub-canvas">
        {props.toastMessage && <div data-testid="ws-toast">{props.toastMessage}</div>}
        <button type="button" onClick={() => props.onClearToast?.()}>
          ClearToast
        </button>
        <button
          type="button"
          onClick={() => props.onNodeSelect?.(props.rawNodes?.[1] || props.rawNodes?.[0])}
        >
          SelectSecondNode
        </button>
        <button type="button" onClick={() => props.onEdgeClick?.({}, props.rawEdges?.[0])}>
          ClickFirstEdge
        </button>
        <button type="button" onClick={() => props.onConnect?.({ source: 'r1', target: 'c1' })}>
          ConnectValid
        </button>
        <button type="button" onClick={() => props.onConnect?.({ source: 'c1', target: 'r1' })}>
          ConnectInvalid
        </button>
        <button
          type="button"
          onClick={() => props.onReconnect?.({ id: 'e1' }, { source: 'r1', target: 'c1' })}
        >
          ReconnectValid
        </button>
        <button
          type="button"
          onClick={() => props.onReconnect?.({ id: 'e1' }, { source: 'c1', target: 'r1' })}
        >
          ReconnectInvalid
        </button>
        <button type="button" onClick={() => props.onStartEditing?.('b1')}>
          StartEdit
        </button>
        <button type="button" onClick={() => props.onCancelEditing?.()}>
          CancelEdit
        </button>
        <button type="button" onClick={() => props.onSaveLabel?.('b1', 'Edited Branch')}>
          SaveLabel
        </button>
        <button type="button" onClick={() => props.onAddChild?.('r1')}>
          CanvasAddChild
        </button>
        <button type="button" onClick={() => props.onAddSibling?.('r1')}>
          CanvasAddSiblingRoot
        </button>
        <button type="button" onClick={() => props.onAddSibling?.('b1')}>
          CanvasAddSiblingBranch
        </button>
        <button type="button" onClick={() => props.onDeleteNode?.('r1')}>
          CanvasDeleteRoot
        </button>
        <button type="button" onClick={() => props.onDeleteNode?.('b1')}>
          CanvasDeleteBranch
        </button>
        <button type="button" onClick={() => props.onDeleteNode?.('c1')}>
          CanvasDeleteLeaf
        </button>
        <button type="button" onClick={() => props.onPaneClick?.()}>
          PaneClick
        </button>
        <button type="button" onClick={() => props.onViewportChange?.({ x: 5, y: 6, zoom: 1.1 })}>
          ViewportChange
        </button>
      </div>
    )
  },
}))

beforeEach(() => {
  const storage = new Map()
  vi.stubGlobal('localStorage', {
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, String(value)),
    removeItem: (key) => storage.delete(key),
    clear: () => storage.clear(),
  })
})

afterEach(() => vi.unstubAllGlobals())

describe('Coverage: DashboardSearchSkeleton, MindMapCard, DashboardPage, CreateMapPage', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
    vi.spyOn(authService, 'getCurrentUser').mockReturnValue({
      id: 'u1',
      name: 'Ada',
      email: 'ada@test.com',
    })
    vi.spyOn(authService, 'getMe').mockResolvedValue({
      success: true,
      user: { id: 'u1', name: 'Ada', email: 'ada@test.com' },
    })
  })

  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('DashboardSearchSkeleton and MindMapCard cover all visual branches', () => {
    const onCreate = vi.fn()
    const { rerender } = render(
      <DashboardSearchSkeleton
        showingSkeleton={true}
        searchQuery=""
        maps={[]}
        onCreateNewMap={onCreate}
      />,
    )
    expect(document.querySelector('.dashboard-skeleton-grid')).toBeTruthy()

    rerender(
      <DashboardSearchSkeleton
        showingSkeleton={false}
        searchQuery="quantum"
        maps={[]}
        onCreateNewMap={onCreate}
      />,
    )
    expect(screen.getByText('No matching mind maps')).toBeTruthy()

    rerender(
      <DashboardSearchSkeleton
        showingSkeleton={false}
        searchQuery=""
        maps={[]}
        onCreateNewMap={onCreate}
      />,
    )
    expect(screen.getByText('No mind maps found')).toBeTruthy()

    rerender(
      <DashboardSearchSkeleton
        showingSkeleton={false}
        searchQuery=""
        maps={[{ id: '1' }]}
        onCreateNewMap={onCreate}
      />,
    )
    expect(document.body.textContent).toBe('')

    // MindMapCard bookmark & delete callbacks + generating badge
    const onCardClick = vi.fn()
    const onBookmark = vi.fn()
    const onDelete = vi.fn()
    render(
      <MindMapCard
        map={{
          id: 'm1',
          title: 'Gen Map',
          node_count: 5,
          latest_job_status: 'running',
          latest_job_progress: 40,
          bookmarked: true,
        }}
        onClick={onCardClick}
        onToggleBookmark={onBookmark}
        onDelete={onDelete}
      />,
    )
    fireEvent.click(screen.getByLabelText('Remove from archive'))
    fireEvent.click(screen.getByLabelText('Delete mind map'))
    fireEvent.click(screen.getByText('Gen Map'))
    expect(onBookmark).toHaveBeenCalledWith('m1')
    expect(onDelete).toHaveBeenCalledWith('m1', 'Gen Map')
    expect(onCardClick).toHaveBeenCalled()
  })

  it('DashboardPage covers sort, archive tab, search debounce, load more, card navigation, and delete error', async () => {
    const page1 = Array.from({ length: 20 }, (_, i) => ({
      id: `m-${i}`,
      title: i === 0 ? 'Zulu Map' : i === 1 ? 'Alpha Map' : `Map ${i}`,
      node_count: 3,
      latest_job_status: i === 0 ? 'running' : 'completed',
      latest_job_type: i === 0 ? 'generate' : undefined,
      latest_job_id: i === 0 ? 'job-0' : undefined,
      is_public: i === 1,
    }))

    vi.spyOn(mindMapService, 'getMaps')
      .mockResolvedValueOnce(page1)
      .mockResolvedValueOnce(page1)
      .mockResolvedValueOnce([{ id: 'm-20', title: 'Extra Map', node_count: 2 }])
      .mockResolvedValue(page1)
    vi.spyOn(mindMapService, 'searchMaps').mockResolvedValueOnce([
      { id: 'm-1', title: 'Alpha Map', node_count: 3 },
    ])
    vi.spyOn(mindMapService, 'deleteMap').mockRejectedValueOnce(new Error('Cannot delete map'))
    vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)

    render(
      <AuthProvider>
        <MindMapProvider>
          <MemoryRouter initialEntries={['/dashboard']}>
            <Routes>
              <Route path="/dashboard" element={<DashboardPage />} />
              <Route path="/create" element={<div>Create Target</div>} />
              <Route path="/generating" element={<div>Generating Target</div>} />
              <Route path="/editor/:id" element={<div>Editor Target</div>} />
            </Routes>
          </MemoryRouter>
        </MindMapProvider>
      </AuthProvider>,
    )

    await waitFor(() => expect(screen.getByText('Zulu Map')).toBeTruthy())

    // Sort by title
    fireEvent.change(screen.getByLabelText('Sort mind maps'), { target: { value: 'title' } })

    // Load more maps button
    fireEvent.click(screen.getByRole('button', { name: 'Load more maps' }))
    await waitFor(() => expect(screen.getAllByText('Extra Map').length).toBeGreaterThan(0))

    // Delete cancel then delete fail banner
    const delBtns = screen.getAllByLabelText('Delete mind map')
    fireEvent.click(delBtns[0])
    expect(mindMapService.deleteMap).not.toHaveBeenCalled()

    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    fireEvent.click(delBtns[0])
    await waitFor(() => expect(screen.getByText('Cannot delete map')).toBeTruthy())
    errSpy.mockRestore()

    // Search input + clear button
    const searchInput = screen.getByPlaceholderText('Search maps...')
    fireEvent.change(searchInput, { target: { value: 'Alpha' } })
    await waitFor(() => expect(mindMapService.searchMaps).toHaveBeenCalledWith('Alpha', 20), {
      timeout: 2000,
    })
    fireEvent.click(screen.getByLabelText('Clear search'))

    // Archive tab (empty archive state -> View All Maps button)
    fireEvent.click(screen.getByRole('tab', { name: /Archive/i }))
    await waitFor(() => expect(screen.getByText('Your Archive is empty')).toBeTruthy())
    fireEvent.click(screen.getByRole('button', { name: 'View All Maps' }))

    // Card click: generating map navigates to /generating (wait for clear-search debounce)
    await waitFor(() => expect(screen.getByText('Zulu Map')).toBeTruthy(), { timeout: 2000 })
    fireEvent.click(screen.getByText('Zulu Map'))
    await waitFor(() => expect(screen.getByText('Generating Target')).toBeTruthy())
  })

  it('CreateMapPage covers draft filePreviews hydration, suggestions, detail level, empty validation, and submit error', async () => {
    vi.spyOn(mindMapService, 'getMaps').mockResolvedValue([])
    vi.spyOn(mindMapService, 'createMap').mockRejectedValueOnce(new Error('DB down'))

    function SeedDraftAndRender() {
      const { draftMap, setDraftMap } = useMindMap()
      const [seeded, setSeeded] = React.useState(false)
      React.useEffect(() => {
        setDraftMap({
          title: '',
          topic: '',
          thoughts: '',
          detailLevel: 'overview',
          purpose: 'general',
          files: [new File(['x'], 'bad.exe')],
          filePreviews: [{ name: 'bad.exe', size: '1 B', type: 'app', error: 'Unsupported' }],
          seedUrl: '',
        })
        setSeeded(true)
      }, [setDraftMap])
      return seeded && draftMap.filePreviews?.length > 0 ? <CreateMapPage /> : null
    }

    render(
      <AuthProvider>
        <MindMapProvider>
          <MemoryRouter initialEntries={['/create']}>
            <CreateMapPage />
          </MemoryRouter>
        </MindMapProvider>
      </AuthProvider>,
    )

    // Empty submit shows error
    fireEvent.click(screen.getByRole('button', { name: /Generate mind map/i }))
    expect(
      screen.getByText(/Please provide a topic, some thoughts, attach a document/i),
    ).toBeTruthy()

    // Click suggestion chip & detail level
    fireEvent.click(screen.getByRole('button', { name: /Renewable Energy/i }))
    fireEvent.click(screen.getByRole('button', { name: /Detailed/i }))

    // Submit -> createMap rejects -> shows error
    fireEvent.click(screen.getByRole('button', { name: /Generate mind map/i }))
    await waitFor(() => expect(screen.getByText('DB down')).toBeTruthy())

    cleanup()
    // Render with pre-seeded draftMap filePreviews
    render(
      <AuthProvider>
        <MindMapProvider>
          <MemoryRouter initialEntries={['/create']}>
            <SeedDraftAndRender />
          </MemoryRouter>
        </MindMapProvider>
      </AuthProvider>,
    )
    expect(screen.getByText('bad.exe')).toBeTruthy()
  })
})

describe('Coverage: EditorPage, GenerationProgressView tails, EditorWorkspace', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    Element.prototype.scrollIntoView = vi.fn()
    vi.spyOn(authService, 'getCurrentUser').mockReturnValue({ id: 'u1', email: 'u@test.com' })
    vi.spyOn(authService, 'getMe').mockResolvedValue({
      success: true,
      user: { id: 'u1', email: 'u@test.com' },
    })
    vi.spyOn(mindMapService, 'getMaps').mockResolvedValue([])
    vi.spyOn(mindMapService, 'getSnapshots').mockResolvedValue([
      {
        id: 's1',
        version_number: 1,
        trigger_source: 'manual',
        snapshot_data: { nodes: [], edges: [] },
      },
    ])
    vi.spyOn(mindMapService, 'getChatHistory').mockResolvedValue({
      messages: [
        {
          id: 'msg-act',
          role: 'assistant',
          content: 'Action proposal',
          proposed_action: { explanation: 'Add nodes' },
        },
      ],
    })
    vi.spyOn(mindMapService, 'getNodeComments').mockResolvedValue([])
  })

  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('EditorPage handles active job resumption, regen cancel, viewport persistence, and Back navigation', async () => {
    vi.spyOn(mindMapService, 'getMapById').mockResolvedValueOnce({
      id: 'm1',
      title: 'Editor Map',
      view_x: 10,
      view_y: 20,
      view_zoom: 1.5,
      latest_job_status: 'running',
      latest_job_type: 'regenerate_full',
      latest_job_id: 'job-r1',
      version: 2,
    })
    vi.spyOn(mindMapService, 'pollJobStatus').mockResolvedValue({
      status: 'completed',
      progress: 100,
    })
    vi.spyOn(mindMapService, 'getMapById').mockResolvedValue({
      id: 'm1',
      title: 'Editor Map Updated',
      version: 3,
    })
    vi.spyOn(mindMapService, 'getMapGraph').mockResolvedValue({
      nodes: [{ id: 'r1', label: 'Root', node_type: 'root', pos_x: 0, pos_y: 0 }],
      edges: [],
      version: 3,
    })
    vi.spyOn(mindMapService, 'updateMap').mockRejectedValueOnce(new Error('vp err'))
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})

    render(
      <AuthProvider>
        <MindMapProvider>
          <MemoryRouter initialEntries={['/editor/m1']}>
            <Routes>
              <Route path="/editor/:id" element={<EditorPage />} />
              <Route path="/dashboard" element={<div>Dash Home</div>} />
            </Routes>
          </MemoryRouter>
        </MindMapProvider>
      </AuthProvider>,
    )

    await waitFor(() => expect(screen.getByDisplayValue('Editor Map Updated')).toBeTruthy(), {
      timeout: 4000,
    })

    // Trigger viewport change error catch & clear toast
    fireEvent.click(screen.getByRole('button', { name: 'ViewportChange' }))
    fireEvent.click(screen.getByRole('button', { name: 'ClearToast' }))
    await waitFor(() => expect(warnSpy).toHaveBeenCalled())
    warnSpy.mockRestore()

    // Trigger regeneration cancel inside EditorPage
    vi.spyOn(mindMapService, 'regenerateMap').mockResolvedValueOnce({ job_id: 'job-cancel-1' })
    vi.spyOn(mindMapService, 'pollJobStatus').mockResolvedValue({ status: 'running', progress: 10 })
    vi.spyOn(mindMapService, 'cancelJob').mockResolvedValue({ status: 'cancelled' })
    fireEvent.click(screen.getByRole('button', { name: /Regenerate/i }))
    fireEvent.change(screen.getByPlaceholderText(/Expand on supply chain/i), {
      target: { value: 'Try regen' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Regenerate Graph' }))
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /Cancel regeneration/i })).toBeTruthy(),
    )
    fireEvent.click(screen.getByRole('button', { name: /Cancel regeneration/i }))
    fireEvent.click(screen.getByRole('button', { name: /Confirm cancel/i }))
    await waitFor(() =>
      expect(
        screen.getByText(/Regeneration cancelled\. Existing mind map preserved\./i),
      ).toBeTruthy(),
    )
  })

  it('GenerationProgressView covers regen cancel default navigate and unmount timer cleanup', async () => {
    vi.spyOn(mindMapService, 'pollJobStatus').mockResolvedValue({
      status: 'running',
      progress: 30,
    })
    vi.spyOn(mindMapService, 'cancelJob').mockResolvedValue({ status: 'cancelled' })

    const { unmount } = render(
      <AuthProvider>
        <MemoryRouter initialEntries={['/generating']}>
          <Routes>
            <Route
              path="/generating"
              element={
                <GenerationProgressView
                  mapId="m-gen"
                  jobId="j-gen"
                  isRegeneration={true}
                  mapTitle="Gen"
                />
              }
            />
            <Route path="/editor/:id" element={<div>Editor After Cancel</div>} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>,
    )

    // Wait a tick for poll timer to be scheduled
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50))
    })

    // Cancel regeneration without onCancel prop -> navigates to /editor/:id
    fireEvent.click(screen.getByRole('button', { name: /Cancel regeneration/i }))
    fireEvent.click(screen.getByRole('button', { name: /Confirm cancel/i }))
    await waitFor(() => expect(screen.getByText('Editor After Cancel')).toBeTruthy())
    unmount()
  })

  it('EditorWorkspace covers outline mode, modals, inspectors, canvas ops, chat actions, branch regen, and history', async () => {
    Object.assign(navigator, {
      clipboard: { writeText: vi.fn() },
    })

    vi.spyOn(exportSvc, 'exportMindMap')
      .mockRejectedValueOnce(new Error('Export boom'))
      .mockResolvedValueOnce({ fileName: 'test.pdf', format: 'pdf' })
    vi.spyOn(mindMapService, 'updateMap').mockResolvedValue({ id: 'm1', title: 'Workspace Map' })
    vi.spyOn(mindMapService, 'updateMapGraph').mockResolvedValue({ version: 2 })
    vi.spyOn(mindMapService, 'restoreSnapshot').mockResolvedValue({
      snapshot_data: {
        nodes: [
          { id: 'r1', label: 'Root', node_type: 'root', pos_x: 100, pos_y: 100 },
          { id: 'b1', label: 'Branch', node_type: 'branch', pos_x: 200, pos_y: 200 },
          { id: 'c1', label: 'Leaf', node_type: 'concept', pos_x: 300, pos_y: 300 },
        ],
        edges: [
          { id: 'e1', source_node_id: 'r1', target_node_id: 'b1', label: 'has' },
          { id: 'e2', source_node_id: 'b1', target_node_id: 'c1', label: 'sub' },
        ],
      },
      new_version: 5,
    })
    vi.spyOn(mindMapService, 'deleteSnapshot').mockResolvedValue({ ok: true })
    vi.spyOn(mindMapService, 'confirmProposedAction')
      .mockResolvedValueOnce({ data: { job_id: 'chat-job-1' } })
      .mockResolvedValueOnce({ updated_message: { metadata: { execution_status: 'dismissed' } } })
    vi.spyOn(mindMapService, 'pollJobStatus').mockResolvedValueOnce({
      status: 'completed',
      percent_complete: 100,
    })
    vi.spyOn(mindMapService, 'getMapGraph').mockResolvedValue({
      nodes: [
        { id: 'r1', label: 'Root', node_type: 'root', pos_x: 100, pos_y: 100 },
        { id: 'b1', label: 'Branch', node_type: 'branch', pos_x: 200, pos_y: 200 },
        { id: 'c1', label: 'Leaf', node_type: 'concept', pos_x: 300, pos_y: 300 },
      ],
      edges: [
        { id: 'e1', source_node_id: 'r1', target_node_id: 'b1', label: 'has' },
        { id: 'e2', source_node_id: 'b1', target_node_id: 'c1', label: 'sub' },
      ],
      version: 6,
    })
    vi.spyOn(mindMapService, 'regenerateBranch').mockResolvedValueOnce({ job_id: 'br-job-1' })
    vi.spyOn(mindMapService, 'pollJobStatus').mockResolvedValueOnce({
      status: 'completed',
      progress_percent: 100,
    })

    const onRegenerate = vi.fn()
    const onBack = vi.fn()

    render(
      <MindMapProvider>
        <EditorWorkspace
          mapId="m1"
          initialTitle="Workspace Map"
          initialNodes={[
            { id: 'r1', label: 'Root', node_type: 'root', pos_x: 100, pos_y: 100 },
            { id: 'b1', label: 'Branch', node_type: 'branch', pos_x: 200, pos_y: 200 },
            { id: 'c1', label: 'Leaf', node_type: 'concept', pos_x: 300, pos_y: 300 },
          ]}
          initialEdges={[
            { id: 'e1', source_node_id: 'r1', target_node_id: 'b1', label: 'has' },
            { id: 'e2', source_node_id: 'b1', target_node_id: 'c1', label: 'sub' },
          ]}
          initialVersion={1}
          researchWarnings={['Search degraded']}
          onRegenerate={onRegenerate}
          onBack={onBack}
        />
      </MindMapProvider>,
    )

    // Dismiss research banner
    expect(screen.getByText('Search degraded')).toBeTruthy()
    fireEvent.click(screen.getByLabelText('Dismiss research notice'))

    // Share button
    fireEvent.click(screen.getByRole('button', { name: /Share/i }))
    expect(navigator.clipboard.writeText).toHaveBeenCalled()

    // Export modal: fail then succeed
    fireEvent.click(screen.getByRole('button', { name: /Export/i }))
    fireEvent.click(screen.getByRole('button', { name: /^Export$/i }))
    await waitFor(() => expect(screen.getByRole('alert').textContent).toBe('Export boom'))
    fireEvent.click(screen.getByRole('button', { name: /^Export$/i }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    // Regenerate modal
    fireEvent.click(screen.getByRole('button', { name: /Regenerate/i }))
    fireEvent.change(screen.getByPlaceholderText(/Expand on supply chain/i), {
      target: { value: 'Deepen' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Regenerate Graph' }))
    expect(onRegenerate).toHaveBeenCalledWith({ instruction: 'Deepen', detailLevel: 'overview' })

    // Outline view & back to canvas via node selection
    fireEvent.click(screen.getByRole('button', { name: 'Outline' }))
    fireEvent.click(screen.getByText('Branch'))

    // Canvas operations: connect, reconnect, inline edit, add child/sibling, delete root, delete branch confirm
    fireEvent.click(screen.getByRole('button', { name: 'ConnectValid' }))
    fireEvent.click(screen.getByRole('button', { name: 'ConnectInvalid' }))
    fireEvent.click(screen.getByRole('button', { name: 'ReconnectValid' }))
    fireEvent.click(screen.getByRole('button', { name: 'ReconnectInvalid' }))
    fireEvent.click(screen.getByRole('button', { name: 'StartEdit' }))
    fireEvent.click(screen.getByRole('button', { name: 'CancelEdit' }))
    fireEvent.click(screen.getByRole('button', { name: 'SaveLabel' }))
    fireEvent.click(screen.getByRole('button', { name: 'CanvasAddChild' }))
    fireEvent.click(screen.getByRole('button', { name: 'CanvasAddSiblingRoot' }))
    fireEvent.click(screen.getByRole('button', { name: 'CanvasAddSiblingBranch' }))
    fireEvent.click(screen.getByRole('button', { name: 'CanvasDeleteRoot' }))
    fireEvent.click(screen.getByRole('button', { name: 'CanvasDeleteBranch' }))
    expect(screen.getByText('Delete Branch?')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Delete Branch' }))

    // Undo / Redo via Ctrl+Z and Ctrl+Y
    fireEvent.keyDown(window, { key: 'z', ctrlKey: true })
    fireEvent.keyDown(window, { key: 'y', ctrlKey: true })
    fireEvent.keyDown(window, { key: 'z', ctrlKey: true, shiftKey: true })

    // Edge click -> EdgeInspector save & delete
    fireEvent.click(screen.getByRole('button', { name: 'ClickFirstEdge' }))
    fireEvent.change(screen.getByLabelText(/Edge Label/i), { target: { value: 'links' } })
    fireEvent.click(document.querySelector('.edge-inspector-btn-save'))
    vi.spyOn(window, 'confirm').mockReturnValueOnce(true)
    fireEvent.click(document.querySelector('.edge-inspector-btn-delete'))

    // Select node -> NodeInspector -> Branch regen + Add Edge flow
    fireEvent.click(screen.getByRole('button', { name: 'SelectSecondNode' }))
    fireEvent.click(screen.getByRole('button', { name: /Add Edge/i }))
    fireEvent.click(screen.getByRole('button', { name: 'SelectSecondNode' }))
    fireEvent.click(screen.getByRole('button', { name: 'SelectSecondNode' }))
    fireEvent.click(screen.getByRole('button', { name: /Regenerate Branch/i }))
    await waitFor(() => expect(mindMapService.regenerateBranch).toHaveBeenCalled(), {
      timeout: 3000,
    })

    // Chat drawer -> confirm proposed action with job_id polling
    fireEvent.click(screen.getByLabelText('Toggle chat'))
    await waitFor(() => expect(screen.getByText('Add nodes')).toBeTruthy())
    fireEvent.click(screen.getByRole('button', { name: /Confirm/i }))
    await waitFor(
      () => expect(screen.getByTestId('ws-toast').textContent).toContain('Proposed action'),
      { timeout: 3000 },
    )

    // History drawer -> restore snapshot
    fireEvent.click(screen.getByLabelText('Version history'))
    await waitFor(() => expect(screen.getByText('Version 1')).toBeTruthy())
    fireEvent.click(screen.getByLabelText('Restore version'))
    fireEvent.click(screen.getByRole('button', { name: 'Restore Version' }))
    await waitFor(() => expect(mindMapService.restoreSnapshot).toHaveBeenCalled())
  })

  it('EditorWorkspace covers 409 conflict, branch regen fail, chat dismiss, free-floating node, and modal cancels', async () => {
    vi.spyOn(mindMapService, 'updateMap').mockResolvedValue({ id: 'm2', title: 'Conflict Map' })
    const err409 = Object.assign(new Error('409 Conflict'), { status: 409 })
    vi.spyOn(mindMapService, 'updateMapGraph').mockRejectedValueOnce(err409)
    vi.spyOn(mindMapService, 'regenerateBranch').mockRejectedValueOnce(new Error('Branch fail'))
    vi.spyOn(mindMapService, 'getChatHistory').mockResolvedValue({
      messages: [
        {
          id: 'msg-dis',
          role: 'assistant',
          content: 'See node',
          metadata: { cited_node_ids: ['r1'] },
          proposed_action: { explanation: 'Dismiss me' },
        },
      ],
    })
    vi.spyOn(mindMapService, 'confirmProposedAction').mockResolvedValueOnce({
      updated_message: { metadata: { execution_status: 'dismissed' } },
    })

    render(
      <MindMapProvider>
        <EditorWorkspace
          mapId="m2"
          initialTitle="Conflict Map"
          initialNodes={[
            { id: 'r1', label: 'Root', node_type: 'root', pos_x: 100, pos_y: 100 },
            { id: 'b1', label: 'Branch', node_type: 'branch', pos_x: 200, pos_y: 200 },
            { id: 'c1', label: 'Leaf', node_type: 'concept', pos_x: 300, pos_y: 300 },
          ]}
          initialEdges={[
            { id: 'e1', source_node_id: 'r1', target_node_id: 'b1', label: 'has' },
            { id: 'e2', source_node_id: 'b1', target_node_id: 'c1', label: 'sub' },
          ]}
          initialVersion={1}
          onRegenerate={vi.fn()}
        />
      </MindMapProvider>,
    )

    // Add free-floating node (select "(None - Free Floating Node)")
    fireEvent.click(screen.getByRole('button', { name: /Add Node/i }))
    fireEvent.change(screen.getByLabelText(/Connect to Existing Node/i), { target: { value: '' } })
    fireEvent.click(screen.getByRole('button', { name: /Create Node/i }))

    // Trigger save retry -> hits 409 conflict toast
    fireEvent.click(screen.getByRole('button', { name: 'SaveLabel' }))
    await waitFor(
      () =>
        expect(screen.getByTestId('ws-toast').textContent).toContain(
          'Conflict: Mind map was modified concurrently',
        ),
      { timeout: 2000 },
    )

    // Regenerate modal cancel
    fireEvent.click(screen.getByTitle('Regenerate whole map with AI'))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))

    // Delete branch cancel
    fireEvent.click(screen.getByRole('button', { name: 'CanvasDeleteBranch' }))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))

    // Branch regen fail
    fireEvent.click(screen.getByRole('button', { name: 'SelectSecondNode' }))
    fireEvent.click(screen.getByRole('button', { name: /Regenerate Branch/i }))
    await waitFor(() =>
      expect(screen.getByTestId('ws-toast').textContent).toContain('Branch regeneration failed'),
    )

    // Chat dismiss + cited node click
    fireEvent.click(screen.getByLabelText('Toggle chat'))
    await waitFor(() => expect(screen.getByText('Dismiss me')).toBeTruthy())
    fireEvent.click(screen.getByRole('button', { name: /Dismiss/i }))
    fireEvent.click(screen.getAllByText('Root')[0])
  })
})
