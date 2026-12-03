// @vitest-environment jsdom

import React from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { EditorWorkspace } from '../components/canvas/EditorWorkspace'

const api = vi.hoisted(() => ({
  updateMap: vi.fn(),
  getMapGraph: vi.fn(),
  updateMapGraph: vi.fn(),
  getChatHistory: vi.fn(),
  getNodeComments: vi.fn(),
  regenerateBranch: vi.fn(),
  pollJobStatus: vi.fn(),
  confirmProposedAction: vi.fn(),
  exportMindMap: vi.fn(),
}))

vi.mock('../context/MindMapContext', () => ({ useMindMap: () => ({ updateMap: api.updateMap }) }))
vi.mock('../services/mindMapService', () => ({ mindMapService: api }))
vi.mock('../services/exportService', () => ({ exportMindMap: api.exportMindMap }))

// The canvas's renderer is replaced by controls that emit its callback contract.
vi.mock('../components/canvas/MindMapCanvas', () => ({
  MindMapCanvas: ({
    rawNodes,
    rawEdges,
    onNodeSelect,
    onDeleteNode,
    onAddSibling,
    onConnect,
    onReconnect,
    onNodePositionChange,
    onEdgeClick,
    onPaneClick,
    toastMessage,
  }) => (
    <>
      <output aria-label="Canvas feedback">{toastMessage}</output>
      <button onClick={onPaneClick}>Clear selection</button>
      <ul aria-label="Canvas nodes">
        {rawNodes.map((node) => (
          <li key={node.id}>
            <button onClick={() => onNodeSelect(node)}>{node.label}</button>
            <button onClick={() => onDeleteNode(node.id)}>Remove {node.label}</button>
            <button onClick={() => onAddSibling(node.id)}>Sibling of {node.label}</button>
          </li>
        ))}
      </ul>
      {rawEdges.map((edge) => (
        <button key={edge.id} onClick={(event) => onEdgeClick(event, edge)}>
          Inspect {edge.label}
        </button>
      ))}
      <button onClick={() => onNodePositionChange('child', 20, 30)}>Move child</button>
      <button onClick={() => onConnect({ source: 'root', target: 'root' })}>Connect to self</button>
      <button onClick={() => onConnect({ source: 'root', target: 'leaf' })}>Connect to leaf</button>
      <button onClick={() => onReconnect(rawEdges[0], { source: 'child', target: 'root' })}>
        Reverse root edge
      </button>
      <button onClick={() => onReconnect(rawEdges[1], { source: 'root', target: 'leaf' })}>
        Move leaf under root
      </button>
    </>
  ),
}))

vi.mock('../components/canvas/NodeInspector', () => ({
  NodeInspector: ({
    selectedNode,
    onRegenerateBranch,
    regenerationStatus,
    onUpdateDescription,
    onStartAddEdge,
  }) => (
    <>
      <output aria-label="Branch progress">{regenerationStatus}</output>
      <button onClick={() => onStartAddEdge(selectedNode.id)}>Start an edge from selection</button>
      <button onClick={() => onRegenerateBranch(selectedNode.id, 'Expand')}>
        Expand selected branch
      </button>
      <button onClick={() => onUpdateDescription(selectedNode.id, 'Updated concept')}>
        Edit selected description
      </button>
    </>
  ),
}))

vi.mock('../components/canvas/ExportModal', () => ({
  ExportModal: ({ errorMessage, isExporting, progress, onExport, onClose }) => (
    <div role="dialog" aria-label="Export map">
      <div>{errorMessage}</div>
      <div>{isExporting ? 'Exporting ' + progress : ''}</div>
      <button onClick={() => onExport({ format: 'pdf' })}>Download PDF</button>
      <button onClick={onClose}>Close export</button>
    </div>
  ),
}))

const initialNodes = [
  { id: 'root', label: 'Root', node_type: 'root' },
  { id: 'child', label: 'Child', node_type: 'branch' },
  { id: 'leaf', label: 'Leaf', node_type: 'default' },
]
const initialEdges = [
  { id: 'r-c', source_node_id: 'root', target_node_id: 'child', label: 'A' },
  { id: 'c-l', source_node_id: 'child', target_node_id: 'leaf', label: 'B' },
]

function showEditor(props = {}) {
  return render(
    <EditorWorkspace
      mapId="mindmap"
      initialTitle="Ecology"
      initialVersion={7}
      initialNodes={initialNodes}
      initialEdges={initialEdges}
      {...props}
    />,
  )
}

function choose(name) {
  fireEvent.click(screen.getByRole('button', { name }))
}

async function tick(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('scrollIntoView', vi.fn())
  Element.prototype.scrollIntoView = vi.fn()
  vi.resetAllMocks()
  api.updateMap.mockResolvedValue({})
  api.getMapGraph.mockResolvedValue({ version: 7 })
  api.updateMapGraph.mockResolvedValue({ version: 8 })
  api.getChatHistory.mockResolvedValue([])
  api.getNodeComments.mockResolvedValue([])
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  Reflect.deleteProperty(Element.prototype, 'scrollIntoView')
})

describe('editor graph interactions', () => {
  it('rejects invalid connections, protects the root, and confirms a branch deletion', async () => {
    showEditor()
    await tick()
    choose('Connect to self')
    expect(screen.getByLabelText('Canvas feedback').textContent).toMatch(/itself/)
    choose('Reverse root edge')
    expect(screen.getByLabelText('Canvas feedback').textContent).toMatch(/root|cycle/i)
    choose('Sibling of Root')
    expect(screen.getByLabelText('Canvas feedback').textContent).toMatch(/cannot have siblings/)
    choose('Remove Root')
    expect(screen.getByLabelText('Canvas feedback').textContent).toMatch(/cannot be deleted/)
    choose('Connect to leaf')
    expect(screen.getByLabelText('Canvas feedback').textContent).toBe('Concepts connected.')
    choose('Remove Child')
    expect(screen.getByRole('heading', { name: 'Delete Branch?' })).toBeTruthy()
    choose('Cancel')
    expect(screen.getByRole('button', { name: 'Child', exact: true })).toBeTruthy()
    choose('Remove Child')
    choose('Delete Branch')
    expect(screen.queryByRole('button', { name: 'Child', exact: true })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Leaf', exact: true })).toBeNull()
    expect(screen.getByLabelText('Canvas feedback').textContent).toMatch(/sub-concepts deleted/)
    await tick(450)
    expect(api.updateMapGraph.mock.lastCall[1].nodes.map((n) => n.id)).toEqual(['root'])
  })

  it('persists graph changes with the latest version and flushes changes before leaving', async () => {
    const onBack = vi.fn()
    const onDirtyChange = vi.fn()
    showEditor({ onBack, onDirtyChange })
    await tick()
    choose('Move child')
    await tick(450)
    expect(api.updateMapGraph).toHaveBeenLastCalledWith('mindmap', {
      nodes: expect.arrayContaining([
        expect.objectContaining({ id: 'child', pos_x: 20, pos_y: 30 }),
      ]),
      edges: initialEdges,
      expected_version: 7,
    })
    expect(onDirtyChange.mock.calls.flat()).toEqual([false, true, false])
    choose('Child')
    choose('Edit selected description')
    choose('Return to Dashboard')
    await tick()
    expect(api.updateMapGraph.mock.lastCall[1].expected_version).toBe(8)
    expect(onBack).toHaveBeenCalledOnce()
  })

  it.each([
    [{ detail: { error: 'OptimisticLockConflict' } }, /Conflict: Mind map/],
    [new Error('offline'), /Unable to save latest changes/],
  ])('keeps the editor open after a failed save', async (error, warning) => {
    const onBack = vi.fn()
    api.updateMapGraph.mockRejectedValue(error)
    showEditor({ onBack })
    await tick()
    choose('Move child')
    choose('Return to Dashboard')
    await tick()
    expect(onBack).not.toHaveBeenCalled()
    expect(screen.getByLabelText('Canvas feedback').textContent).toMatch(warning)
  })

  it('blocks graph persistence when there is no known version', async () => {
    const onBack = vi.fn()
    api.getMapGraph.mockResolvedValue({})
    showEditor({ onBack, initialVersion: null })
    await tick()
    choose('Move child')
    choose('Return to Dashboard')
    await tick()
    expect(api.getMapGraph).toHaveBeenCalledWith('mindmap')
    expect(api.updateMapGraph).not.toHaveBeenCalled()
    expect(onBack).not.toHaveBeenCalled()
    expect(screen.getByLabelText('Canvas feedback').textContent).toMatch(
      /Unable to determine graph version/,
    )
  })
})

describe('editor generation and export', () => {
  it('polls branch generation, reports progress, and replaces the canvas upon completion', async () => {
    api.regenerateBranch.mockResolvedValue({ job_id: 'job' })
    api.pollJobStatus
      .mockResolvedValueOnce({ status: 'running', progress_percent: 45 })
      .mockResolvedValueOnce({ status: 'completed' })
    api.getMapGraph.mockResolvedValue({ nodes: [{ id: 'new', label: 'Regenerated' }], version: 9 })
    showEditor()
    await tick()
    choose('Child')
    choose('Expand selected branch')
    await tick(1000)
    expect(screen.getByLabelText('Branch progress').textContent).toMatch(/45%/)
    await tick(1000)
    expect(api.regenerateBranch).toHaveBeenCalledWith('mindmap', 'child', { instruction: 'Expand' })
    expect(api.pollJobStatus).toHaveBeenLastCalledWith('mindmap', 'job')
    expect(screen.getByRole('button', { name: 'Regenerated', exact: true })).toBeTruthy()
    expect(screen.getByLabelText('Canvas feedback').textContent).toMatch(/successfully regenerated/)
  })

  it('preserves the current branch on worker failure', async () => {
    api.regenerateBranch.mockResolvedValue({ job_id: 'job' })
    api.pollJobStatus.mockResolvedValue({ status: 'rejected', error_message: 'Invalid draft' })
    showEditor()
    await tick()
    choose('Child')
    choose('Expand selected branch')
    await tick(1000)
    expect(screen.getByRole('button', { name: 'Child', exact: true })).toBeTruthy()
    expect(screen.getByLabelText('Canvas feedback').textContent).toMatch(
      /Invalid draft.*Canvas state preserved/,
    )
    expect(api.getMapGraph).not.toHaveBeenCalled()
  })

  it('disables an empty regeneration request and sends the trimmed instruction and selected detail', async () => {
    const onRegenerate = vi.fn()
    showEditor({ onRegenerate })
    await tick()
    fireEvent.click(screen.getByTitle('Regenerate whole map with AI'))
    const submit = screen.getByRole('button', { name: 'Regenerate Graph' })
    expect(submit.disabled).toBe(true)
    fireEvent.change(screen.getByPlaceholderText(/Expand on supply chain/), {
      target: { value: '  Add food chains  ' },
    })
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'detailed' } })
    fireEvent.click(submit)
    expect(onRegenerate).toHaveBeenCalledWith({
      instruction: 'Add food chains',
      detailLevel: 'detailed',
    })
    expect(screen.queryByRole('button', { name: 'Regenerate Graph' })).toBeNull()
  })

  it('keeps export errors visible and prevents closing a running export', async () => {
    api.exportMindMap.mockRejectedValueOnce(new Error('Renderer busy'))
    let finish
    api.exportMindMap.mockImplementationOnce(({ onProgress }) => {
      onProgress(35)
      return new Promise((resolve) => {
        finish = resolve
      })
    })
    showEditor()
    await tick()
    choose(/Export$/)
    choose('Download PDF')
    await tick()
    expect(screen.getByText('Renderer busy')).toBeTruthy()
    choose('Download PDF')
    expect(screen.getByText('Exporting 35')).toBeTruthy()
    choose('Close export')
    expect(screen.getByRole('dialog', { name: 'Export map' })).toBeTruthy()
    await act(async () => finish({ format: 'pdf' }))
    expect(screen.queryByRole('dialog', { name: 'Export map' })).toBeNull()
    expect(screen.getByLabelText('Canvas feedback').textContent).toBe('PDF exported successfully.')
  })
})

describe('editor chat proposals', () => {
  function startChat() {
    api.getChatHistory.mockResolvedValue({
      messages: [
        {
          id: 'proposal',
          role: 'assistant',
          content: 'Suggested update',
          proposed_action: { instruction: 'Expand' },
        },
      ],
    })
    showEditor()
    choose('Toggle chat')
  }

  it('refreshes the graph after a queued proposal completes and reports progress in chat', async () => {
    api.confirmProposedAction.mockResolvedValue({ data: { job_id: 'proposal-job' } })
    api.pollJobStatus
      .mockResolvedValueOnce({ status: 'running', percent_complete: 30 })
      .mockResolvedValueOnce({ status: 'completed' })
    api.getMapGraph.mockResolvedValue({
      version: 12,
      nodes: [{ id: 'new', label: 'Expanded graph' }],
    })

    startChat()
    await tick()
    choose(/Confirm$/)
    await tick(1000)
    expect(screen.getByText(/Regenerating branch.*30%/)).toBeTruthy()
    await tick(1000)
    expect(api.confirmProposedAction).toHaveBeenCalledWith('proposal', true)
    expect(api.pollJobStatus).toHaveBeenCalledWith('mindmap', 'proposal-job')
    expect(screen.getByText(/Branch regeneration complete/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Expanded graph' })).toBeTruthy()
    expect(screen.getByLabelText('Canvas feedback').textContent).toMatch(/successfully applied/)
  })

  it('leaves the current graph visible and reports the failed chat generation', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    api.confirmProposedAction.mockResolvedValue({ job_id: 'proposal-job' })
    api.pollJobStatus.mockResolvedValue({ status: 'failed', error_message: 'Queue failed' })
    startChat()
    await tick()
    choose(/Confirm$/)
    await tick(1000)
    expect(screen.getByText(/Regeneration failed: Queue failed/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Child', exact: true })).toBeTruthy()
    expect(api.getMapGraph).not.toHaveBeenCalled()
    expect(warn).toHaveBeenCalledOnce()
  })

  it('dismisses a proposed change without polling or replacing the graph', async () => {
    api.confirmProposedAction.mockResolvedValue({})
    startChat()
    await tick()
    choose(/Dismiss$/)
    await tick()
    expect(api.confirmProposedAction).toHaveBeenCalledWith('proposal', false)
    expect(api.pollJobStatus).not.toHaveBeenCalled()
    expect(api.getMapGraph).not.toHaveBeenCalled()
    expect(screen.getByText('Proposal Dismissed')).toBeTruthy()
  })
})

describe('editor authoring controls', () => {
  it('shares and persists trimmed titles and undoes and redoes a deletion', async () => {
    const clipboard = vi.fn()
    const previousClipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: clipboard },
    })
    try {
      const onTitleChange = vi.fn()
      showEditor({ onTitleChange })
      await tick()
      const title = screen.getByPlaceholderText('Untitled Map')
      fireEvent.change(title, { target: { value: '  Forest topics  ' } })
      fireEvent.blur(title)
      await tick()
      expect(onTitleChange).toHaveBeenCalledWith('  Forest topics  ')
      expect(api.updateMap).toHaveBeenLastCalledWith('mindmap', { title: 'Forest topics' })
      choose(/Share$/)
      expect(clipboard).toHaveBeenCalledWith(window.location.href)
      expect(screen.getByLabelText('Canvas feedback').textContent).toMatch(/copied/)
      choose('Remove Leaf')
      expect(screen.queryByRole('button', { name: 'Leaf', exact: true })).toBeNull()
      fireEvent.keyDown(window, { key: 'z', ctrlKey: true })
      expect(screen.getByRole('button', { name: 'Leaf', exact: true })).toBeTruthy()
      fireEvent.keyDown(window, { key: 'y', ctrlKey: true })
      expect(screen.queryByRole('button', { name: 'Leaf', exact: true })).toBeNull()
      choose('Sibling of Child')
      await tick(450)
      expect(api.updateMapGraph.mock.lastCall[1].nodes.length).toBe(3)
    } finally {
      if (previousClipboard) Object.defineProperty(navigator, 'clipboard', previousClipboard)
      else Reflect.deleteProperty(navigator, 'clipboard')
    }
  })

  it('creates a child with its relationship and saves then deletes a selected edge', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    showEditor()
    await tick()
    choose(/Add Node$/)
    fireEvent.change(screen.getByLabelText(/Concept Label/), { target: { value: 'Soil' } })
    fireEvent.change(screen.getByLabelText(/Description/), { target: { value: 'Organic matter' } })
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'child' } })
    fireEvent.change(screen.getByPlaceholderText(/requires, formulated/), {
      target: { value: 'enriches' },
    })
    fireEvent.submit(screen.getByLabelText(/Concept Label/).form)
    expect(screen.getByRole('button', { name: 'Soil', exact: true })).toBeTruthy()
    choose('Inspect enriches')
    const input = screen.getByRole('textbox', { name: /Edge Label/ })
    fireEvent.change(input, { target: { value: ' cycles nutrients ' } })
    fireEvent.submit(input.form)
    await tick(450)
    expect(api.updateMapGraph.mock.lastCall[1].edges).toContainEqual(
      expect.objectContaining({
        source_node_id: 'child',
        label: 'cycles nutrients',
      }),
    )
    fireEvent.click(screen.getByTitle('Delete this connection'))
    expect(screen.queryByRole('region', { name: 'Edge Inspector' })).toBeNull()
    expect(screen.getByLabelText('Canvas feedback').textContent).toBe('Edge removed.')
    await tick(450)
    expect(api.updateMapGraph.mock.lastCall[1].edges).toEqual(initialEdges)
  })

  it('connects from the inspector, clears edge selection on the pane, and preserves warnings until dismissed', async () => {
    showEditor({ researchWarnings: ['Some sources were unavailable'] })
    await tick()
    expect(screen.getByText('Some sources were unavailable')).toBeTruthy()
    choose('Root')
    choose('Start an edge from selection')
    choose('Child')
    expect(screen.getByLabelText('Canvas feedback').textContent).toMatch(
      /already exists|already connected/,
    )
    choose('Root')
    choose('Start an edge from selection')
    choose('Leaf')
    expect(screen.getByLabelText('Canvas feedback').textContent).toBe('Concepts connected.')
    choose('Inspect A')
    expect(screen.getByRole('region', { name: 'Edge Inspector' })).toBeTruthy()
    choose('Clear selection')
    expect(screen.queryByRole('region', { name: 'Edge Inspector' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /Dismiss/ }))
    expect(screen.queryByText('Some sources were unavailable')).toBeNull()
    await tick(450)
    expect(api.updateMapGraph.mock.lastCall[1].edges).toHaveLength(3)
  })
})

it('persists a valid reconnection and keeps the node identifiers', async () => {
  showEditor()
  await tick()
  choose('Move leaf under root')
  expect(screen.getByLabelText('Canvas feedback').textContent).toBe('Connection updated.')
  await tick(450)
  expect(api.updateMapGraph).toHaveBeenCalledWith(
    'mindmap',
    expect.objectContaining({
      edges: expect.arrayContaining([
        expect.objectContaining({ id: 'c-l', source_node_id: 'root', target_node_id: 'leaf' }),
      ]),
    }),
  )
})

it.each([
  ['timeout', 'mindmap', { job_id: 'job' }, /timed out/],
  ['missing worker job', 'mindmap', {}, /job could not be created/],
  ['missing map', null, {}, /identifier missing/],
])(
  'preserves the canvas when branch regeneration fails with %s',
  async (reason, mapId, receipt, message) => {
    api.regenerateBranch.mockResolvedValue(receipt)
    api.pollJobStatus.mockResolvedValue({ status: 'running', progress_percent: 49 })
    showEditor({ mapId })
    await tick()
    choose('Child')
    choose('Expand selected branch')
    await tick(reason === 'timeout' ? 61000 : 0)
    expect(screen.getByRole('button', { name: 'Child', exact: true })).toBeTruthy()
    expect(screen.getByLabelText('Canvas feedback').textContent).toMatch(message)
    expect(api.getMapGraph).not.toHaveBeenCalled()
  },
)

it('delegates title blur and dismisses an idle export dialog', async () => {
  const onTitleBlur = vi.fn()
  showEditor({ onTitleBlur })
  fireEvent.blur(screen.getByPlaceholderText('Untitled Map'))
  expect(onTitleBlur).toHaveBeenCalledOnce()
  choose(/Export$/)
  choose('Close export')
  expect(screen.queryByRole('dialog', { name: 'Export map' })).toBeNull()
  expect(api.exportMindMap).not.toHaveBeenCalled()
})
