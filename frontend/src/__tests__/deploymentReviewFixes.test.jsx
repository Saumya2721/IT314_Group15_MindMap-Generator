// @vitest-environment jsdom

import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, cleanup, fireEvent, waitFor, act } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { MindMapProvider } from '../context/MindMapContext'
import { mindMapService } from '../services/mindMapService'
import { isInvalidRootTarget } from '../utils/connectionGuards'
import { EditorWorkspace } from '../components/canvas/EditorWorkspace'
import AddNodeDialog from '../components/canvas/AddNodeDialog'
import { GenerationProgressView } from '../components/generator/GenerationProgressView'
import DashboardPage from '../pages/DashboardPage'
import EditorPage from '../pages/EditorPage'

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
    user: { id: 'user-1', email: 'test@example.com', role: 'user' },
    logout: vi.fn(),
  }),
}))

vi.mock('../components/canvas/MindMapCanvas', () => ({
  MindMapCanvas: ({ onNodePositionChange, rawNodes = [] }) => (
    <div data-testid="mock-canvas">
      <button
        type="button"
        onClick={() => onNodePositionChange?.(rawNodes[0]?.id || 'n-root', 250, 120)}
      >
        Drag First Node
      </button>
    </div>
  ),
}))

describe('Deployment Review Fixes (#16, #17, #18, #19, #23, #25)', () => {
  afterEach(() => {
    cleanup()
  })

  beforeEach(() => {
    vi.restoreAllMocks()
    mockNavigate.mockReset()
    vi.spyOn(mindMapService, 'getMaps').mockResolvedValue([])
    vi.spyOn(mindMapService, 'updateMap').mockResolvedValue({ id: 'map-1', title: 'Updated' })
    vi.spyOn(mindMapService, 'getSnapshots').mockResolvedValue([])
  })

  it('#23: serializes saves with updated versions and routes Add Node through unified autosave without createNode/createEdge races', async () => {
    let resolveFirstSave
    const firstSavePromise = new Promise((resolve) => {
      resolveFirstSave = resolve
    })

    const updateGraphSpy = vi
      .spyOn(mindMapService, 'updateMapGraph')
      .mockReturnValueOnce(firstSavePromise)
      .mockResolvedValueOnce({ map_id: 'map-queue', version: 3 })
    const createNodeSpy = vi.spyOn(mindMapService, 'createNode')
    const createEdgeSpy = vi.spyOn(mindMapService, 'createEdge')
    const onBack = vi.fn()

    const initialNodes = [
      { id: 'n-root', label: 'Central Root', node_type: 'root', pos_x: 100, pos_y: 100 },
    ]

    render(
      <MemoryRouter>
        <MindMapProvider>
          <EditorWorkspace
            mapId="map-queue"
            initialTitle="Queue Test Map"
            initialNodes={initialNodes}
            initialEdges={[]}
            initialVersion={1}
            onBack={onBack}
          />
        </MindMapProvider>
      </MemoryRouter>,
    )

    // 1. Add a child node -> stays local until autosave/flush, NO competing createNode/createEdge calls
    fireEvent.click(screen.getByRole('button', { name: /Add Node/i }))
    fireEvent.click(screen.getByRole('button', { name: /Create Node/i }))
    expect(createNodeSpy).not.toHaveBeenCalled()
    expect(createEdgeSpy).not.toHaveBeenCalled()

    // Flush first save -> sends expected_version: 1 with 2 nodes + 1 edge
    fireEvent.click(screen.getByRole('button', { name: 'Return to Dashboard' }))
    await waitFor(() => expect(updateGraphSpy).toHaveBeenCalledTimes(1))
    expect(updateGraphSpy.mock.calls[0][1].expected_version).toBe(1)
    expect(updateGraphSpy.mock.calls[0][1].nodes).toHaveLength(2)
    expect(updateGraphSpy.mock.calls[0][1].edges).toHaveLength(1)

    // 2. Make a second edit while first save is STILL in flight + click Back
    fireEvent.click(screen.getByRole('button', { name: 'Drag First Node' }))
    fireEvent.click(screen.getByRole('button', { name: 'Return to Dashboard' }))
    // Must still only have 1 save in-flight (no parallel save with stale expected_version=1!)
    expect(updateGraphSpy).toHaveBeenCalledTimes(1)
    expect(onBack).not.toHaveBeenCalled()

    // 3. Complete first save -> queued second pass immediately sends expected_version: 2 -> then navigates Back
    resolveFirstSave({ map_id: 'map-queue', version: 2 })
    await waitFor(() => {
      expect(updateGraphSpy).toHaveBeenCalledTimes(2)
      expect(onBack).toHaveBeenCalledTimes(1)
    })
    expect(updateGraphSpy.mock.calls[1][1].expected_version).toBe(2)
  })

  it('#25: all-default graph hides Root option in AddNodeDialog, defaults parent to structural root, and blocks incoming edges to root', () => {
    const allDefaultNodes = [
      { id: 'n-top', label: 'Top Concept', node_type: 'default', pos_x: 0, pos_y: 0 },
      { id: 'n-sub', label: 'Sub Concept', node_type: 'default', pos_x: 0, pos_y: 200 },
    ]
    const edges = [{ id: 'e1', source_node_id: 'n-top', target_node_id: 'n-sub' }]

    expect(isInvalidRootTarget(allDefaultNodes, 'n-top', edges)).toBe(true)
    expect(isInvalidRootTarget(allDefaultNodes, 'n-sub', edges)).toBe(false)

    const onConfirm = vi.fn()
    render(
      <AddNodeDialog
        isOpen={true}
        availableNodes={allDefaultNodes}
        availableEdges={edges}
        initialParentId={null}
        onConfirm={onConfirm}
        onCancel={vi.fn()}
      />,
    )

    // Root option must NOT appear on non-empty canvas even when root node_type is 'default'
    expect(screen.queryByText(/Central Theme/i)).toBeNull()
    expect(screen.getAllByText(/Top Concept/i).length).toBeGreaterThanOrEqual(1)

    // Submitting attaches to structural root ('n-top') as Branch
    fireEvent.click(screen.getByRole('button', { name: /Create Node/i }))
    expect(onConfirm).toHaveBeenCalledWith(
      expect.objectContaining({
        nodeType: 'branch',
        connectToNodeId: 'n-top',
      }),
    )
  })

  it('#16 & #17: GenerationProgressView awaits in-flight dispatch before cancelling and resumes polling if cancel fails', async () => {
    let resolveDispatch
    vi.spyOn(mindMapService, 'generateMap').mockReturnValueOnce(
      new Promise((resolve) => {
        resolveDispatch = resolve
      }),
    )
    const cancelSpy = vi
      .spyOn(mindMapService, 'cancelJob')
      .mockResolvedValueOnce({ cancelled: true, status: 'rejected', deleted_draft: false })
    const onCancel = vi.fn()

    const { unmount } = render(
      <MemoryRouter>
        <GenerationProgressView
          mapId="map-c16"
          initialParams={{ topic: 'Physics' }}
          onCancel={onCancel}
          fullPage={false}
        />
      </MemoryRouter>,
    )

    fireEvent.click(screen.getByRole('button', { name: /Cancel generation/i }))
    fireEvent.click(screen.getByRole('button', { name: 'Confirm cancel' }))

    // Still waiting on generateMap; onCancel has not fired prematurely
    expect(onCancel).not.toHaveBeenCalled()
    expect(cancelSpy).not.toHaveBeenCalled()

    await act(async () => {
      resolveDispatch({ job_id: 'job-c16-late' })
    })

    await waitFor(() => {
      expect(cancelSpy).toHaveBeenCalledWith('map-c16', 'job-c16-late', {
        delete_empty_draft: true,
      })
      expect(onCancel).toHaveBeenCalledTimes(1)
    })
    unmount()

    // #17: When cancelJob fails, polling resumes automatically on subsequent tick
    const pollSpy = vi
      .spyOn(mindMapService, 'pollJobStatus')
      .mockResolvedValueOnce({ id: 'job-r17', status: 'running', progress_percent: 60 })
    vi.spyOn(mindMapService, 'cancelJob').mockRejectedValueOnce(
      new Error('Temporary network error'),
    )

    render(
      <MemoryRouter>
        <GenerationProgressView mapId="map-r17" jobId="job-r17" fullPage={false} />
      </MemoryRouter>,
    )

    fireEvent.click(screen.getByRole('button', { name: /Cancel generation/i }))
    fireEvent.click(screen.getByRole('button', { name: 'Confirm cancel' }))

    await waitFor(
      () => {
        expect(pollSpy).toHaveBeenCalledWith('map-r17', 'job-r17')
      },
      { timeout: 2500 },
    )
  })

  it('#18 & #19: Dashboard opens active chat_turn maps in Editor instead of Generator and EditorPage resumes active generate jobs', async () => {
    vi.spyOn(mindMapService, 'getMaps').mockResolvedValue([
      {
        id: 'map-chat-active',
        title: 'Chatting Map',
        node_count: 5,
        latest_job_id: 'job-chat-1',
        latest_job_status: 'running',
        latest_job_type: 'chat_turn',
      },
    ])

    render(
      <MemoryRouter>
        <MindMapProvider>
          <DashboardPage />
        </MindMapProvider>
      </MemoryRouter>,
    )

    const chatCard = await screen.findByText('Chatting Map')
    fireEvent.click(chatCard)
    expect(mockNavigate).toHaveBeenCalledWith('/editor/map-chat-active')

    // Direct URL open of EditorPage with active 'generate' resumes progress view
    vi.spyOn(mindMapService, 'getMapById').mockResolvedValueOnce({
      id: 'map-gen-active',
      title: 'Generating Map',
      version: 1,
      latest_job_id: 'job-gen-99',
      latest_job_status: 'running',
      latest_job_type: 'generate',
    })
    vi.spyOn(mindMapService, 'pollJobStatus').mockResolvedValue({
      id: 'job-gen-99',
      status: 'running',
      progress_percent: 30,
    })

    render(
      <MemoryRouter initialEntries={['/editor/map-gen-active']}>
        <MindMapProvider>
          <Routes>
            <Route path="/editor/:id" element={<EditorPage />} />
          </Routes>
        </MindMapProvider>
      </MemoryRouter>,
    )

    expect(await screen.findByRole('button', { name: /Cancel generation/i })).toBeDefined()
  })
})
