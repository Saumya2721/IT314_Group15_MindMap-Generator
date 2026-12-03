// @vitest-environment jsdom
import React from 'react'
import {
  act,
  cleanup,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import GeneratingPage from '../pages/GeneratingPage'
import { useCanvasViewport } from '../components/canvas/useCanvasViewport'
import { mindMapService } from '../services/mindMapService'

const context = vi.hoisted(() => ({ draftMap: null }))

vi.mock('../context/MindMapContext', () => ({ useMindMap: () => context }))
vi.mock('../services/mindMapService', () => ({
  mindMapService: {
    getMapById: vi.fn(),
    getMapGraph: vi.fn(),
    regenerateMap: vi.fn(),
  },
}))
vi.mock('../components/canvas/EditorWorkspace', () => ({
  EditorWorkspace: ({
    initialTitle,
    initialNodes,
    initialEdges,
    initialVersion,
    onTitleChange,
    onRegenerate,
    onBack,
    toastMessage,
    onClearToast,
    researchWarnings,
  }) => (
    <>
      <h1>{initialTitle}</h1>
      <output>
        Version {initialVersion}; {initialNodes.length} nodes; {initialEdges.length} edges
      </output>
      <p>{researchWarnings.join(', ')}</p>
      <p>{toastMessage}</p>
      <button onClick={() => onTitleChange('Renamed map')}>Rename</button>
      <button
        onClick={() => onRegenerate({ instruction: 'Add examples', detailLevel: 'detailed' })}
      >
        Regenerate
      </button>
      <button onClick={() => onRegenerate({})}>Empty regeneration</button>
      <button onClick={onClearToast}>Clear notice</button>
      <button onClick={onBack}>Back</button>
    </>
  ),
}))
vi.mock('../components/generator/GenerationProgressView', () => ({
  GenerationProgressView: ({
    initialParams,
    mapId,
    jobId,
    isRegeneration,
    onCancel,
    onComplete,
    onError,
  }) => (
    <>
      <h1>{isRegeneration ? 'Regenerating' : 'Generating'}</h1>
      <output>{jobId || JSON.stringify(initialParams)}</output>
      <button onClick={onCancel}>Cancel generation</button>
      <button onClick={() => onError('Generation stopped')}>Report error</button>
      <button
        onClick={() =>
          onComplete({
            mapId: mapId || 'new-map',
            graphData: { nodes: [{ id: 'n' }], edges: [], version: 4 },
            mapData: { title: 'Fresh map' },
            job: { result: { research_warnings: ['Source unavailable'] } },
          })
        }
      >
        Complete
      </button>
    </>
  ),
}))

beforeEach(() => {
  vi.resetAllMocks()
  context.draftMap = null
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

function open(entry) {
  return render(
    <MemoryRouter
      initialEntries={[entry]}
      future={{ v7_startTransition: true, v7_relativeSplatPath: true }}
    >
      <Routes>
        <Route path="/generating" element={<GeneratingPage />} />
        <Route path="/editor/:id" element={<GeneratingPage />} />
        <Route path="/create" element={<p>New map form</p>} />
        <Route path="/dashboard" element={<p>Dashboard route</p>} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('generation page lifecycle', () => {
  it('uses draft inputs and returns to map creation when first generation is cancelled', () => {
    context.draftMap = {
      topic: 'Trees',
      thoughts: 'Branches',
      detailLevel: 'detailed',
      purpose: 'study',
      seedUrl: 'https://example.org/notes',
    }
    open('/generating')
    const params = JSON.parse(screen.getByRole('status').textContent)
    expect(params).toMatchObject({
      topic: 'Trees',
      ideas: 'Branches',
      detail_level: 'detailed',
      purpose: 'study',
      files: [],
      seed_url: 'https://example.org/notes',
    })
    fireEvent.click(screen.getByRole('button', { name: 'Report error' }))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel generation' }))
    expect(screen.getByText('New map form')).toBeTruthy()
  })

  it.each(['generate', 'regenerate_full'])(
    'reopens the progress view for a pending %s job',
    async (jobType) => {
      mindMapService.getMapById.mockResolvedValue({
        title: 'Stored map',
        latest_job_type: jobType,
        latest_job_status: 'pending',
        latest_job_id: 'pending-job',
      })
      mindMapService.getMapGraph.mockResolvedValue({
        nodes: [{ id: 'root' }],
        edges: [],
        version: 3,
      })
      open('/editor/map-1')
      expect(screen.getByText('Loading knowledge graph...')).toBeTruthy()
      expect(
        await screen.findByRole('heading', {
          name: jobType === 'generate' ? 'Generating' : 'Regenerating',
        }),
      ).toBeTruthy()
      expect(screen.getByRole('status').textContent).toBe('pending-job')
    },
  )

  it('reopens the editor for a chat job and keeps its graph when regeneration fails', async () => {
    mindMapService.getMapById.mockResolvedValue({
      title: 'Stored map',
      latest_job_type: 'chat',
      latest_job_status: 'running',
    })
    mindMapService.getMapGraph.mockResolvedValue({
      nodes: [{ id: 'root' }],
      edges: [{ id: 'a' }],
      version: 7,
    })
    mindMapService.regenerateMap.mockRejectedValue(new Error('Queue offline'))
    open('/editor/map-1')
    expect(await screen.findByRole('heading', { name: 'Stored map' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Empty regeneration' }))
    expect(mindMapService.regenerateMap).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Regenerate' }))
    expect(await screen.findByText('Queue offline')).toBeTruthy()
    expect(screen.getByText('Version 7; 1 nodes; 1 edges')).toBeTruthy()
    expect(mindMapService.regenerateMap).toHaveBeenCalledExactlyOnceWith('map-1', {
      instruction: 'Add examples',
      detail_level: 'detailed',
    })
    fireEvent.click(screen.getByRole('button', { name: 'Rename' }))
    expect(screen.getByRole('heading', { name: 'Renamed map' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Clear notice' }))
    expect(screen.queryByText('Queue offline')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    expect(screen.getByText('Dashboard route')).toBeTruthy()
  })

  it('keeps a map accessible when graph loading fails independently', async () => {
    mindMapService.getMapById.mockResolvedValue({ title: 'Stored map' })
    mindMapService.getMapGraph.mockRejectedValue(new Error('Missing graph'))
    open('/editor/map-1')
    expect(await screen.findByRole('heading', { name: 'Stored map' })).toBeTruthy()
    expect(screen.getByText(/0 nodes; 0 edges/)).toBeTruthy()
  })

  it('reports a map load failure and leaves the loading view', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    mindMapService.getMapById.mockRejectedValue(new Error('Network offline'))
    mindMapService.getMapGraph.mockResolvedValue({ nodes: [], edges: [] })
    open('/editor/map-1')
    expect(await screen.findByText('Error loading map: Network offline')).toBeTruthy()
  })

  it('preserves the current map when cancelling regeneration and routes to the editor', async () => {
    mindMapService.getMapById.mockResolvedValue({ title: 'Stored map' })
    mindMapService.getMapGraph.mockResolvedValue({ nodes: [{ id: 'root' }], edges: [], version: 7 })
    open({
      pathname: '/generating',
      state: { mapId: 'map-1', jobId: 'regen-1', isRegeneration: true },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Cancel generation' }))
    expect(await screen.findByRole('heading', { name: 'Stored map' })).toBeTruthy()
    expect(screen.getByText('Version 7; 1 nodes; 0 edges')).toBeTruthy()
  })

  it('applies completion data on a map already loaded by the editor', async () => {
    mindMapService.getMapById.mockResolvedValue({
      title: 'Title',
      latest_job_type: 'generate',
      latest_job_status: 'running',
      latest_job_id: 'job-1',
    })
    mindMapService.getMapGraph.mockResolvedValue({ nodes: [], edges: [], version: 1 })
    open('/editor/map-1')
    fireEvent.click(await screen.findByRole('button', { name: 'Complete' }))
    expect(screen.getByRole('heading', { name: 'Fresh map' })).toBeTruthy()
    expect(screen.getByText('Version 4; 1 nodes; 0 edges')).toBeTruthy()
    expect(screen.getByText('Source unavailable')).toBeTruthy()
  })

  it('navigates to the new map editor once generation finishes', async () => {
    mindMapService.getMapById.mockResolvedValue({ title: 'Fresh map' })
    mindMapService.getMapGraph.mockResolvedValue({ nodes: [{ id: 'root' }], edges: [], version: 4 })
    open('/generating')
    fireEvent.click(screen.getByRole('button', { name: 'Complete' }))
    await waitFor(() =>
      expect(mindMapService.getMapById).toHaveBeenCalledExactlyOnceWith('new-map'),
    )
    expect(await screen.findByRole('heading', { name: 'Fresh map' })).toBeTruthy()
  })
})

describe('canvas viewport hook', () => {
  it('restores the persisted viewport and debounces multiple captures to the newest value', () => {
    vi.useFakeTimers()
    const initialViewport = { x: 3, y: 4, zoom: 1.2 }
    const first = { x: 20, y: 30, zoom: 2 }
    const second = { x: 40, y: 50, zoom: 3 }
    const api = {
      fitView: vi.fn(),
      setViewport: vi.fn(),
      getViewport: vi.fn().mockReturnValueOnce(first).mockReturnValue(second),
    }
    const onViewportChange = vi.fn()
    const { result } = renderHook(() =>
      useCanvasViewport({
        initialViewport,
        flowApiRef: { current: api },
        onViewportChange,
      }),
    )
    act(() => vi.advanceTimersByTime(50))
    expect(api.fitView).toHaveBeenCalledWith({ padding: 0.25 })
    expect(api.setViewport).toHaveBeenCalledWith(initialViewport)
    act(() => result.current.capture())
    act(() => vi.advanceTimersByTime(499))
    expect(onViewportChange).not.toHaveBeenCalled()
    act(() => result.current.capture())
    expect(result.current.viewport).toEqual(second)
    act(() => vi.advanceTimersByTime(500))
    expect(onViewportChange).toHaveBeenCalledExactlyOnceWith(second)
  })

  it('ignores viewport read, fit and restore errors from a canvas that is not ready', () => {
    vi.useFakeTimers()
    const initialViewport = { x: 3, y: 4, zoom: 1 }
    const notReady = () => {
      throw new Error('Canvas not ready')
    }
    const getViewport = vi.fn().mockReturnValueOnce(null).mockImplementationOnce(notReady)
    const { result } = renderHook(() =>
      useCanvasViewport({
        initialViewport,
        flowApiRef: { current: { fitView: notReady, setViewport: notReady, getViewport } },
      }),
    )
    act(() => vi.advanceTimersByTime(50))
    act(() => result.current.capture())
    act(() => result.current.capture())
    expect(getViewport).toHaveBeenCalledTimes(2)
    expect(result.current.viewport).toEqual(initialViewport)
  })
})
