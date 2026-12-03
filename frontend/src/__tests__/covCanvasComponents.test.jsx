// @vitest-environment jsdom
import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act, cleanup } from '@testing-library/react'
import { ReactFlowProvider } from '@xyflow/react'

import { mindMapService } from '../services/mindMapService'
import { BranchNode } from '../components/canvas/nodes/BranchNode'
import { ConceptNode } from '../components/canvas/nodes/ConceptNode'
import { RootNode } from '../components/canvas/nodes/RootNode'
import { CanvasDock } from '../components/canvas/CanvasDock'
import { MindMapNode } from '../components/canvas/MindMapNode'
import { ResearchDegradedBanner } from '../components/canvas/ResearchDegradedBanner'
import { SaveStatusBadge } from '../components/canvas/SaveStatusBadge'
import { CanvasTopBar } from '../components/canvas/CanvasTopBar'
import AddNodeDialog from '../components/canvas/AddNodeDialog'
import EdgeInspector from '../components/canvas/EdgeInspector'
import NodeInspector from '../components/canvas/NodeInspector'
import { MapSourcesSidebar } from '../components/canvas/MapSourcesSidebar'
import { ExportModal } from '../components/canvas/ExportModal'
import { MindMapCanvas } from '../components/canvas/MindMapCanvas'
import ChatPanel from '../components/canvas/ChatPanel'
import { VersionHistoryPanel } from '../components/history/VersionHistoryPanel'

import { useCanvasState } from '../components/canvas/useCanvasState'
import { useCanvasViewport } from '../components/canvas/useCanvasViewport'
import {
  useCommentsChat,
  commentsChatReducer,
  INITIAL_COMMENTS_CHAT_STATE,
} from '../components/canvas/useCommentsChat'
import {
  useExportHistory,
  exportHistoryReducer,
  INITIAL_EXPORT_HISTORY_STATE,
} from '../components/canvas/useExportHistory'
import { useSaveStatus, SAVE_STATUS } from '../components/canvas/useSaveStatus'

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class ResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
}

describe('Coverage: Canvas Node Components (RootNode, BranchNode, ConceptNode, MindMapNode)', () => {
  afterEach(() => cleanup())

  it('RootNode, BranchNode, and ConceptNode handle display, double-click, Enter, Escape, and Blur', () => {
    const cases = [
      {
        Comp: RootNode,
        id: 'r1',
        aria: 'Edit central concept title',
        defaultTitle: 'Central Concept',
      },
      { Comp: BranchNode, id: 'b1', aria: 'Edit branch title', defaultTitle: 'Thematic Branch' },
      { Comp: ConceptNode, id: 'c1', aria: 'Edit concept title', defaultTitle: 'Concept Node' },
    ]

    for (const { Comp, id, aria, defaultTitle } of cases) {
      const onStartEditing = vi.fn()
      const onSaveLabel = vi.fn()
      const onCancelEditing = vi.fn()

      const { rerender, unmount } = render(
        <ReactFlowProvider>
          <Comp
            id={id}
            selected={true}
            data={{
              label: 'My Label',
              description: 'Some desc',
              category: 'Cat',
              isEditing: false,
              onStartEditing,
              onSaveLabel,
              onCancelEditing,
            }}
          />
        </ReactFlowProvider>,
      )

      expect(screen.getByText('Some desc')).toBeTruthy()
      fireEvent.doubleClick(screen.getByText('My Label'))
      expect(onStartEditing).toHaveBeenCalledWith(id)

      // Enter editing mode
      rerender(
        <ReactFlowProvider>
          <Comp
            id={id}
            selected={false}
            data={{
              label: '',
              isEditing: true,
              onStartEditing,
              onSaveLabel,
              onCancelEditing,
            }}
          />
        </ReactFlowProvider>,
      )

      const input = screen.getByLabelText(aria)
      expect(input.value).toBe(defaultTitle)
      fireEvent.pointerDown(input)
      fireEvent.click(input)
      fireEvent.doubleClick(input)

      // Escape cancels
      fireEvent.keyDown(input, { key: 'Escape' })
      expect(onCancelEditing).toHaveBeenCalledWith(id)

      // Enter with non-empty saves
      fireEvent.change(input, { target: { value: ' Renamed ' } })
      fireEvent.keyDown(input, { key: 'Enter' })
      expect(onSaveLabel).toHaveBeenCalledWith(id, 'Renamed')

      // Enter with empty cancels
      fireEvent.change(input, { target: { value: '   ' } })
      fireEvent.keyDown(input, { key: 'Enter' })
      expect(onCancelEditing).toHaveBeenCalledTimes(2)

      // Blur empty cancels, blur non-empty saves
      fireEvent.blur(input)
      expect(onCancelEditing).toHaveBeenCalledTimes(3)
      fireEvent.change(input, { target: { value: 'Blurred Save' } })
      fireEvent.blur(input)
      expect(onSaveLabel).toHaveBeenCalledWith(id, 'Blurred Save')

      unmount()
    }
  })

  it('MindMapNode renders label', () => {
    render(<MindMapNode label="Paper Card" />)
    expect(screen.getByText('Paper Card')).toBeTruthy()
  })
})

describe('Coverage: Canvas Controls, TopBar, Banners, Dialogs, Inspectors, Sidebars, ExportModal', () => {
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('CanvasDock, ResearchDegradedBanner, SaveStatusBadge, and CanvasTopBar cover all UI interactions', () => {
    const onZoomIn = vi.fn()
    const onZoomOut = vi.fn()
    const onFitScreen = vi.fn()
    const onAutoLayout = vi.fn()
    render(
      <CanvasDock
        zoom={125}
        onZoomIn={onZoomIn}
        onZoomOut={onZoomOut}
        onFitScreen={onFitScreen}
        onAutoLayout={onAutoLayout}
      />,
    )
    expect(screen.getByText('125%')).toBeTruthy()
    fireEvent.click(screen.getByLabelText('Zoom out'))
    fireEvent.click(screen.getByLabelText('Zoom in'))
    fireEvent.click(screen.getByLabelText('Fit to screen'))
    fireEvent.click(screen.getByRole('button', { name: /Auto-Layout/i }))
    expect(onZoomOut).toHaveBeenCalled()
    expect(onZoomIn).toHaveBeenCalled()
    expect(onFitScreen).toHaveBeenCalled()
    expect(onAutoLayout).toHaveBeenCalled()
    cleanup()

    // ResearchDegradedBanner
    const { rerender } = render(<ResearchDegradedBanner reason={null} />)
    expect(screen.queryByRole('alert')).toBeNull()
    const onDismiss = vi.fn()
    rerender(<ResearchDegradedBanner reason={true} inline onDismiss={onDismiss} />)
    expect(screen.getByRole('alert').textContent).toContain('Live web and academic search')
    fireEvent.click(screen.getByLabelText('Dismiss research notice'))
    expect(onDismiss).toHaveBeenCalled()
    cleanup()

    // SaveStatusBadge: error + click + Enter + Space
    const onRetry = vi.fn()
    render(<SaveStatusBadge status={SAVE_STATUS.ERROR} onRetry={onRetry} />)
    const badge = screen.getByRole('button')
    fireEvent.click(badge)
    fireEvent.keyDown(badge, { key: 'Enter' })
    fireEvent.keyDown(badge, { key: ' ' })
    expect(onRetry).toHaveBeenCalledTimes(3)
    cleanup()

    // CanvasTopBar
    const handlers = {
      onTitleChange: vi.fn(),
      onTitleBlur: vi.fn(),
      onBack: vi.fn(),
      onAddNode: vi.fn(),
      onShare: vi.fn(),
      onExport: vi.fn(),
      onRegenerate: vi.fn(),
      onHistory: vi.fn(),
      onToggleChat: vi.fn(),
      onToggleSources: vi.fn(),
      onUndo: vi.fn(),
      onRedo: vi.fn(),
      onViewModeChange: vi.fn(),
      onSaveRetry: vi.fn(),
    }
    render(
      <CanvasTopBar
        title="Map A"
        canUndo={true}
        canRedo={true}
        viewMode="outline"
        saveStatus="saved"
        {...handlers}
      />,
    )
    fireEvent.change(screen.getByPlaceholderText('Untitled Map'), { target: { value: 'Map B' } })
    fireEvent.blur(screen.getByPlaceholderText('Untitled Map'))
    fireEvent.click(screen.getByLabelText('Return to Dashboard'))
    fireEvent.click(screen.getByLabelText('Undo canvas change'))
    fireEvent.click(screen.getByLabelText('Redo canvas change'))
    fireEvent.click(screen.getByRole('button', { name: 'Canvas' }))
    fireEvent.click(screen.getByRole('button', { name: 'Outline' }))
    fireEvent.click(screen.getByRole('button', { name: /Regenerate/i }))
    fireEvent.click(screen.getByLabelText('Version history'))
    fireEvent.click(screen.getByLabelText('Toggle research sources'))
    fireEvent.click(screen.getByRole('button', { name: /Share/i }))
    fireEvent.click(screen.getByRole('button', { name: /Export/i }))
    fireEvent.click(screen.getByLabelText('Toggle chat'))
    fireEvent.click(screen.getByRole('button', { name: /Add Node/i }))

    expect(handlers.onTitleChange).toHaveBeenCalledWith('Map B')
    expect(handlers.onTitleBlur).toHaveBeenCalled()
    expect(handlers.onBack).toHaveBeenCalled()
    expect(handlers.onUndo).toHaveBeenCalled()
    expect(handlers.onRedo).toHaveBeenCalled()
    expect(handlers.onViewModeChange).toHaveBeenCalledWith('canvas')
    expect(handlers.onViewModeChange).toHaveBeenCalledWith('outline')
    expect(handlers.onRegenerate).toHaveBeenCalled()
    expect(handlers.onHistory).toHaveBeenCalled()
    expect(handlers.onToggleSources).toHaveBeenCalled()
    expect(handlers.onShare).toHaveBeenCalled()
    expect(handlers.onExport).toHaveBeenCalled()
    expect(handlers.onToggleChat).toHaveBeenCalled()
    expect(handlers.onAddNode).toHaveBeenCalled()
  })

  it('AddNodeDialog covers empty canvas root mode, parent selection, type switch, backdrop cancel, and submit', () => {
    const onConfirm = vi.fn()
    const onCancel = vi.fn()
    const nodes = [
      { id: 'r1', label: 'Root', node_type: 'root' },
      { id: 'b1', label: 'Branch', node_type: 'branch' },
    ]
    const { rerender } = render(
      <AddNodeDialog
        isOpen={false}
        availableNodes={nodes}
        availableEdges={[]}
        onConfirm={onConfirm}
        onCancel={onCancel}
      />,
    )
    expect(screen.queryByRole('dialog')).toBeNull()

    rerender(
      <AddNodeDialog
        isOpen={true}
        availableNodes={nodes}
        availableEdges={[]}
        initialParentId="b1"
        onConfirm={onConfirm}
        onCancel={onCancel}
      />,
    )

    fireEvent.change(screen.getByLabelText(/Concept Label/i), { target: { value: '  ' } })
    fireEvent.submit(screen.getByRole('dialog').querySelector('form'))
    expect(onConfirm).not.toHaveBeenCalled()

    fireEvent.change(screen.getByLabelText(/Concept Label/i), { target: { value: 'Subtopic' } })
    fireEvent.change(screen.getByLabelText(/Description/i), { target: { value: 'Formula' } })
    fireEvent.change(screen.getByLabelText(/Connect to Existing Node/i), {
      target: { value: 'b1' },
    })
    fireEvent.change(screen.getByLabelText(/Connecting Edge Label/i), {
      target: { value: 'leads to' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Branch \(Major Category\)/i }))
    fireEvent.submit(screen.getByRole('dialog').querySelector('form'))

    expect(onConfirm).toHaveBeenCalledWith({
      label: 'Subtopic',
      nodeType: 'branch',
      description: 'Formula',
      connectToNodeId: 'b1',
      edgeLabel: 'leads to',
    })

    // Switch parent back to root
    fireEvent.change(screen.getByLabelText(/Connect to Existing Node/i), {
      target: { value: 'r1' },
    })
    fireEvent.click(document.querySelector('.add-node-backdrop'))
    expect(onCancel).toHaveBeenCalled()
  })

  it('EdgeInspector covers save, delete confirmation, and close', async () => {
    const onSave = vi.fn().mockResolvedValue(undefined)
    const onDelete = vi.fn()
    const onClose = vi.fn()
    vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)

    const { rerender } = render(<EdgeInspector edge={null} />)
    expect(screen.queryByRole('region')).toBeNull()

    rerender(
      <EdgeInspector
        edge={{ id: 'e1', label: 'relates to' }}
        sourceNode={{ id: 'n1', label: 'A' }}
        targetNode={{ id: 'n2', title: 'B' }}
        onSave={onSave}
        onDelete={onDelete}
        onClose={onClose}
      />,
    )

    fireEvent.change(screen.getByLabelText(/Edge Label/i), { target: { value: ' derives from ' } })
    fireEvent.click(screen.getByRole('button', { name: /Save/i }))
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith(
        'e1',
        expect.objectContaining({ label: 'derives from', relationship_label: 'derives from' }),
      ),
    )

    // Delete declined then accepted
    fireEvent.click(screen.getByRole('button', { name: /Delete/i }))
    expect(onDelete).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: /Delete/i }))
    expect(onDelete).toHaveBeenCalledWith('e1')
    expect(onClose).toHaveBeenCalled()
  })

  it('NodeInspector covers title/desc edit, grounded sources, actions, branch regen, and comments tabs', () => {
    const callbacks = {
      onClose: vi.fn(),
      onUpdateLabel: vi.fn(),
      onUpdateDescription: vi.fn(),
      onDeleteNode: vi.fn(),
      onAddChild: vi.fn(),
      onAddSibling: vi.fn(),
      onStartAddEdge: vi.fn(),
      onRegenerateBranch: vi.fn(),
      onAddComment: vi.fn(),
      onResolveComment: vi.fn(),
    }

    const node = {
      id: 'n-child',
      label: 'Child Node',
      description: 'Desc',
      nodeType: 'concept',
      category: 'Topic',
      backgroundColor: '#899B72',
      sources: [
        'https://arxiv.org/abs/1234.5678',
        'seed',
        'general',
        'ctx:doc1',
        'Survey (https://en.wikipedia.org/wiki/AI)',
        'Plain Text Source',
        { title: 'Wiki Entry', url: 'https://en.wikipedia.org/wiki/AI' },
      ],
      incomingEdges: [{ id: 'e1', source: 'r1', label: 'has' }],
      outgoingEdges: [],
    }
    const comments = [
      { id: 'c1', text: 'Open note', resolved: false, author: 'Alice', createdAt: '1m ago' },
      { id: 'c2', text: 'Done note', resolved: true, author: 'Bob', createdAt: '2m ago' },
    ]

    const { rerender } = render(
      <NodeInspector
        selectedNode={node}
        comments={comments}
        isRegenerating={false}
        {...callbacks}
      />,
    )

    // Hover SourceAttributionBadge + click CC BY-SA 4.0 link
    const badgeWrap = document.querySelector('.source-attribution-wrap')
    if (badgeWrap) {
      fireEvent.mouseEnter(badgeWrap)
      fireEvent.mouseLeave(badgeWrap)
      fireEvent.focus(badgeWrap)
      fireEvent.blur(badgeWrap)
    }
    const ccLink = screen.queryByLabelText(/Creative Commons Attribution-ShareAlike/i)
    if (ccLink) {
      fireEvent.click(ccLink)
    }

    // Edit title & description
    const titleInput = screen.getByLabelText('Edit node title')
    fireEvent.change(titleInput, { target: { value: 'New Title' } })
    fireEvent.keyDown(titleInput, { key: 'Enter' })
    fireEvent.blur(titleInput)
    expect(callbacks.onUpdateLabel).toHaveBeenCalledWith('n-child', 'New Title')

    const descInput = screen.getByLabelText('Edit node description')
    fireEvent.change(descInput, { target: { value: 'New Desc' } })
    fireEvent.blur(descInput)
    expect(callbacks.onUpdateDescription).toHaveBeenCalledWith('n-child', 'New Desc')

    // Actions
    fireEvent.click(screen.getByRole('button', { name: /Add Child Concept/i }))
    fireEvent.click(screen.getByRole('button', { name: /Add Edge/i }))
    fireEvent.click(screen.getByRole('button', { name: /Add Sibling Concept/i }))
    fireEvent.click(screen.getByRole('button', { name: /Delete Node/i }))
    expect(callbacks.onAddChild).toHaveBeenCalledWith('n-child')
    expect(callbacks.onStartAddEdge).toHaveBeenCalledWith('n-child')
    expect(callbacks.onAddSibling).toHaveBeenCalledWith('n-child')
    expect(callbacks.onDeleteNode).toHaveBeenCalledWith('n-child')

    // Branch regeneration
    fireEvent.change(screen.getByPlaceholderText(/Steering instruction/i), {
      target: { value: 'Expand deeply' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Regenerate Branch/i }))
    expect(callbacks.onRegenerateBranch).toHaveBeenCalledWith('n-child', 'Expand deeply')

    // Comments filter tabs & resolve & post comment
    fireEvent.click(screen.getByRole('button', { name: /Open \(1\)/i }))
    expect(screen.getByText('Open note')).toBeTruthy()
    expect(screen.queryByText('Done note')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: /Resolved \(1\)/i }))
    expect(screen.getByText('Done note')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: /All \(2\)/i }))
    fireEvent.click(screen.getByTitle('Mark as resolved'))
    expect(callbacks.onResolveComment).toHaveBeenCalledWith('n-child', 'c1')

    fireEvent.change(screen.getByPlaceholderText(/Add a comment/i), {
      target: { value: 'Review this' },
    })
    fireEvent.submit(screen.getByPlaceholderText(/Add a comment/i).closest('form'))
    expect(callbacks.onAddComment).toHaveBeenCalledWith('n-child', 'Review this')

    // Regenerating progress state
    rerender(
      <NodeInspector
        selectedNode={node}
        comments={[]}
        isRegenerating={true}
        regenerationProgress={55}
        regenerationStatus="Synthesizing..."
        {...callbacks}
      />,
    )
    expect(screen.getByText('Synthesizing...')).toBeTruthy()
    expect(screen.getByText('55%')).toBeTruthy()
  })

  it('MapSourcesSidebar aggregates sources, filters by type, and selects nodes', () => {
    const onClose = vi.fn()
    const onSelectNode = vi.fn()
    const nodes = [
      { id: 'n1', label: 'Attention', source_url: 'https://arxiv.org/abs/1706.03762' },
      { id: 'n2', label: 'Transformer', source_url: 'https://en.wikipedia.org/wiki/Transformer' },
      { id: 'n3', label: 'Notes', source_type: 'general', source_label: 'Custom Book' },
      { id: 'n4', label: 'Dup', source_url: 'https://arxiv.org/abs/1706.03762' },
      { id: 'n5', label: 'Malformed', source_url: 'not a valid url' },
    ]
    const { rerender } = render(<MapSourcesSidebar isOpen={false} nodes={nodes} />)
    expect(screen.queryByRole('complementary')).toBeNull()

    rerender(
      <MapSourcesSidebar
        isOpen={true}
        nodes={nodes}
        onClose={onClose}
        onSelectNode={onSelectNode}
      />,
    )
    expect(screen.getByText('4 external groundings')).toBeTruthy()
    expect(screen.getByText('CC BY-SA 4.0')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: /arXiv Paper/i }))
    fireEvent.click(screen.getByRole('button', { name: /^All \(/i }))
    fireEvent.click(screen.getByRole('button', { name: 'Attention' }))
    expect(onSelectNode).toHaveBeenCalledWith(expect.objectContaining({ id: 'n1' }))

    fireEvent.click(screen.getByLabelText('Close sources panel'))
    expect(onClose).toHaveBeenCalled()
  })

  it('ExportModal covers format, scope, page size, orientation, scale, background, progress, and error', () => {
    const onClose = vi.fn()
    const onExport = vi.fn()
    const { rerender } = render(
      <ExportModal mapTitle="Demo Map" onClose={onClose} onExport={onExport} />,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Letter' }))
    fireEvent.click(screen.getByRole('button', { name: 'Landscape' }))
    fireEvent.click(screen.getByRole('button', { name: '2x scale' }))
    fireEvent.click(screen.getByRole('button', { name: 'Visible viewport' }))
    fireEvent.click(screen.getByRole('button', { name: 'Dark' }))
    fireEvent.click(screen.getByRole('button', { name: /^Export$/i }))

    expect(onExport).toHaveBeenCalledWith({
      format: 'pdf',
      pageSize: 'Letter',
      orientation: 'landscape',
      scale: '2x',
      background: 'dark',
      scope: 'viewport',
    })

    // Switch to PNG -> transparent option appears -> select transparent -> switch back to PDF -> backdrop close
    fireEvent.click(screen.getByRole('radio', { name: /PNG/i }))
    fireEvent.click(screen.getByRole('button', { name: 'Transparent' }))
    fireEvent.click(screen.getByRole('radio', { name: /PNG/i }))
    fireEvent.click(screen.getByRole('radio', { name: /PDF/i }))
    fireEvent.click(document.querySelector('.em-backdrop'))
    expect(onClose).toHaveBeenCalled()

    // Exporting state + error message
    rerender(
      <ExportModal
        mapTitle="Demo Map"
        onClose={onClose}
        onExport={onExport}
        isExporting={true}
        progress={60}
        errorMessage="Failed to render"
      />,
    )
    expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('60')
    expect(screen.getByRole('alert').textContent).toBe('Failed to render')
  })
})

describe('Coverage: MindMapCanvas, ChatPanel, VersionHistoryPanel', () => {
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('MindMapCanvas renders empty & populated states, toast, keyboard shortcuts, and flowApiRef', () => {
    const { rerender } = render(<MindMapCanvas rawNodes={[]} rawEdges={[]} />)
    expect(screen.getByText('No synthesized knowledge graph yet')).toBeTruthy()

    const flowApiRef = { current: null }
    const onClearToast = vi.fn()
    const onDeleteNode = vi.fn()
    const onAddChild = vi.fn()
    const onAddSibling = vi.fn()
    const onCaptureViewport = vi.fn()

    const rawNodes = [
      { id: 'r1', label: 'Root', node_type: 'root', pos_x: 0, pos_y: 0 },
      { id: 'c1', label: 'Child', node_type: 'concept', pos_x: 200, pos_y: 100 },
    ]
    const rawEdges = [{ id: 'e1', source_node_id: 'r1', target_node_id: 'c1', label: 'has' }]

    rerender(
      <MindMapCanvas
        rawNodes={rawNodes}
        rawEdges={rawEdges}
        toastMessage="Saved!"
        onClearToast={onClearToast}
        flowApiRef={flowApiRef}
        onViewportChange={onCaptureViewport}
        selectedNode={{ id: 'c1', label: 'Child' }}
        onDeleteNode={onDeleteNode}
        onAddChild={onAddChild}
        onAddSibling={onAddSibling}
      />,
    )

    expect(screen.getByText('Saved!')).toBeTruthy()
    fireEvent.click(screen.getByLabelText('Dismiss toast'))
    expect(onClearToast).toHaveBeenCalled()

    const exportContainer = document.getElementById('mindmap-canvas-export')
    fireEvent.keyDown(exportContainer, { key: 'Delete' })
    fireEvent.keyDown(exportContainer, { key: 'Tab' })
    fireEvent.keyDown(exportContainer, { key: 'Enter' })
    expect(onDeleteNode).toHaveBeenCalledWith('c1')
    expect(onAddChild).toHaveBeenCalledWith('c1')
    expect(onAddSibling).toHaveBeenCalledWith('c1')

    expect(flowApiRef.current).toBeTruthy()
    flowApiRef.current.fitAllNodes()
    flowApiRef.current.getViewport()
    flowApiRef.current.setCenter(10, 20, { zoom: 1 })
  })

  it('ChatPanel renders empty suggestions, messages, citations, action cards, error retry, and submits', () => {
    Element.prototype.scrollIntoView = vi.fn()
    const onClose = vi.fn()
    const onSendMessage = vi.fn()
    const onConfirmAction = vi.fn()
    const onDismissAction = vi.fn()
    const onSelectNode = vi.fn()
    const onRetry = vi.fn()

    const nodes = [{ id: 'n1', label: 'Alpha', background_color: '#155e63' }]
    const messages = [
      { id: 'm1', role: 'user', content: 'Hello', created_at: '2026-06-01T10:00:00Z' },
      {
        id: 'm2',
        role: 'assistant',
        content: 'See [node:n1] for details.',
        metadata: {
          progress_percent: 50,
          stage: 'Grounding',
          execution_status: 'in_progress',
          research_warnings: ['Search degraded'],
          cited_node_ids: ['n1', 'missing-id'],
          source_refs: ['https://arxiv.org/abs/1', 'Local Doc'],
        },
        proposed_action: JSON.stringify({ explanation: 'Expand Alpha' }),
      },
      {
        id: 'm3',
        role: 'assistant',
        content: 'Confirmed',
        is_confirmed: true,
        proposed_action: { description: 'Done' },
      },
      {
        id: 'm4',
        role: 'assistant',
        content: 'Dismissed',
        is_confirmed: false,
        proposed_action: { instruction: 'Nope' },
      },
    ]

    const { rerender } = render(
      <ChatPanel
        isOpen={true}
        messages={[]}
        nodes={nodes}
        onClose={onClose}
        onSendMessage={onSendMessage}
      />,
    )

    fireEvent.click(screen.getByText(/What are key frontiers/i))
    expect(screen.getByLabelText('Chat message').value).toContain('key concepts and frontiers')
    fireEvent.click(screen.getByText(/Suggest 3 unexplored/i))
    expect(screen.getByLabelText('Chat message').value).toContain('Suggest 3')

    rerender(
      <ChatPanel
        isOpen={true}
        messages={messages}
        nodes={nodes}
        selectedNode={{ id: 'n1', label: 'Alpha' }}
        isSending={true}
        chatError="Send failed"
        onRetry={onRetry}
        onClose={onClose}
        onSendMessage={onSendMessage}
        onConfirmAction={onConfirmAction}
        onDismissAction={onDismissAction}
        onSelectNode={onSelectNode}
      />,
    )

    expect(screen.getByText('Assistant is synthesizing...')).toBeTruthy()
    expect(screen.getByText('Search degraded')).toBeTruthy()
    expect(screen.getByText('Expand Alpha')).toBeTruthy()
    expect(screen.getByText('Action Confirmed & Applied')).toBeTruthy()
    expect(screen.getByText('Proposal Dismissed')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: /Confirm/i }))
    expect(onConfirmAction).toHaveBeenCalledWith('m2', { explanation: 'Expand Alpha' })
    fireEvent.click(screen.getByRole('button', { name: /Dismiss/i }))
    expect(onDismissAction).toHaveBeenCalledWith('m2')

    fireEvent.click(screen.getByRole('button', { name: /Retry/i }))
    expect(onRetry).toHaveBeenCalled()

    // Dismiss node context chip and send message via Enter
    fireEvent.click(screen.getByLabelText('Remove node context'))
    rerender(
      <ChatPanel
        isOpen={true}
        messages={messages}
        nodes={nodes}
        selectedNode={{ id: 'n1', label: 'Alpha' }}
        isSending={false}
        onClose={onClose}
        onSendMessage={onSendMessage}
      />,
    )
    const input = screen.getByLabelText('Chat message')
    fireEvent.change(input, { target: { value: 'New question' } })
    fireEvent.keyDown(input, { key: 'Enter', shiftKey: false })
    expect(onSendMessage).toHaveBeenCalledWith('New question', expect.anything())

    // Cover full markdown & inline markdown syntax + cited node click + invalid metadata JSON
    const richMsg = {
      id: 'm-rich',
      role: 'assistant',
      content: [
        '## Heading 2',
        '### Heading 3',
        '- Bullet *italic* and **bold** and `code`',
        '* Item 2 with $x^2$ and \\(a+b\\) and \\[c+d\\]',
        '| Col1 | Col2 |',
        '| --- | --- |',
        '| Val1 |',
        '| BadTable1 | BadTable2 |',
        '$$E = mc^2$$',
        '$$',
        'y = mx + b',
        '$$',
        '```js',
        'const x = 1',
        '```',
        'Stale **Old** [node:99999999-9999-9999-9999-999999999999] and [node:00000000-0000-0000-0000-000000000000] and 11111111-1111-1111-1111-111111111111',
        'Unclosed \\(x and \\[y and $$z',
        '```py',
        'print(1)',
      ].join('\n'),
      metadata: '{bad-json',
      proposed_action: '{bad-action-json',
    }
    const richNodes = [
      { id: '11111111-1111-1111-1111-111111111111', label: 'BareUUIDNode', node_type: 'branch' },
    ]
    rerender(
      <ChatPanel
        isOpen={true}
        messages={[
          richMsg,
          {
            id: 'm-cite',
            role: 'assistant',
            content: 'Hi',
            metadata: { cited_node_ids: ['11111111-1111-1111-1111-111111111111'] },
          },
        ]}
        nodes={richNodes}
        onClose={onClose}
        onSendMessage={onSendMessage}
        onSelectNode={onSelectNode}
      />,
    )
    fireEvent.click(screen.getAllByText('BareUUIDNode')[0])
    expect(onSelectNode).toHaveBeenCalled()
  })

  it('VersionHistoryPanel covers loading, empty, list, preview, restore, and delete modals', async () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    const onClose = vi.fn()
    const onRestore = vi
      .fn()
      .mockRejectedValueOnce(new Error('Restore err'))
      .mockResolvedValueOnce({})
    const onDelete = vi.fn().mockRejectedValueOnce(new Error('Del err')).mockResolvedValueOnce({})
    const onCreateSnapshot = vi.fn()

    const { rerender } = render(
      <VersionHistoryPanel mapId="m1" snapshots={[]} snapshotsLoading={true} onClose={onClose} />,
    )
    expect(screen.getByText('Loading version history...')).toBeTruthy()

    rerender(
      <VersionHistoryPanel
        mapId="m1"
        snapshots={[]}
        snapshotsLoading={false}
        onCreateSnapshot={onCreateSnapshot}
        onClose={onClose}
      />,
    )
    expect(screen.getByText('No versions yet')).toBeTruthy()
    fireEvent.click(screen.getAllByRole('button', { name: 'Save Current Version' })[0])
    expect(onCreateSnapshot).toHaveBeenCalledWith('m1')

    const snapshots = [
      {
        id: 's1',
        version_number: 1,
        trigger_source: 'initial_generation',
        label: 'Initial',
        nodes_count: 1,
        edges_count: 0,
        created_at: '2026-06-01T10:00:00Z',
        snapshot_data: { nodes: [{ id: 'n1', label: 'Root', node_type: 'root' }], edges: [] },
      },
      {
        id: 's2',
        version_number: 2,
        trigger_source: 'manual',
        nodes_count: 0,
        edges_count: 0,
        snapshot_data: { nodes: [], edges: [] },
      },
    ]

    vi.spyOn(mindMapService, 'getSnapshotDetail').mockResolvedValueOnce({
      id: 's2',
      snapshot_data: { nodes: [], edges: [] },
    })

    rerender(
      <VersionHistoryPanel
        mapId="m1"
        snapshots={snapshots}
        snapshotsLoading={false}
        onClose={onClose}
        onRestore={onRestore}
        onDelete={onDelete}
        onCreateSnapshot={onCreateSnapshot}
      />,
    )

    // Preview s1 (has inline nodes) and close preview
    fireEvent.click(screen.getAllByLabelText('Preview version')[1])
    expect(screen.getByText('Preview - V1')).toBeTruthy()
    fireEvent.click(screen.getByLabelText('Close preview'))

    // Preview s2 (fetches detail via mindMapService)
    fireEvent.click(screen.getAllByLabelText('Preview version')[0])
    await waitFor(() => expect(screen.getByText('This snapshot has no graph nodes.')).toBeTruthy())

    // Restore confirm: fail then succeed
    fireEvent.click(screen.getByTitle('Restore this version'))
    fireEvent.click(screen.getByRole('button', { name: 'Restore Version' }))
    await waitFor(() => expect(onRestore).toHaveBeenCalledTimes(1))

    fireEvent.click(screen.getByRole('button', { name: 'Restore Version' }))
    await waitFor(() => expect(onClose).toHaveBeenCalled())

    // Close preview so list renders again, then Delete confirm: fail then succeed
    fireEvent.click(screen.getByLabelText('Close preview'))
    fireEvent.click(screen.getAllByLabelText('Delete version')[0])
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(onDelete).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(onDelete).toHaveBeenCalledTimes(2))
    errSpy.mockRestore()
  })
})

describe('Coverage: Canvas Hooks (useCanvasState, useCanvasViewport, useCommentsChat, useExportHistory, useSaveStatus)', () => {
  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('useCanvasState covers setGraphData, updateNode, addNode, updateEdge, deleteEdge, deleteBranch, undo, redo', () => {
    let api
    function Harness() {
      api = useCanvasState({
        initialNodes: [
          { id: 'r1', label: 'Root', node_type: 'root' },
          { id: 'b1', label: 'Branch', node_type: 'branch' },
          { id: 'c1', label: 'Concept', node_type: 'concept' },
        ],
        initialEdges: [
          { id: 'e1', source_node_id: 'r1', target_node_id: 'b1', label: 'has' },
          { id: 'e2', source_node_id: 'b1', target_node_id: 'c1', label: 'sub' },
        ],
      })
      return null
    }
    render(<Harness />)

    act(() => {
      api.setGraphData({
        nodes: [
          { id: 'r1', label: 'Root', node_type: 'root' },
          { id: 'b1', label: 'Branch', node_type: 'branch' },
          { id: 'c1', label: 'Concept', node_type: 'concept' },
        ],
        edges: [
          { id: 'e1', source_node_id: 'r1', target_node_id: 'b1', label: 'has' },
          { id: 'e2', source_node_id: 'b1', target_node_id: 'c1', label: 'sub' },
        ],
      })
      api.updateNodePosition('b1', 150, 250)
      api.updateNodeLabel('b1', 'Renamed Branch')
      api.updateNode('b1', { description: 'Updated desc' })
      api.addNode({ id: 'n-extra', label: 'Extra' })
      api.addChildNode('b1', 'Quick Child')
      api.addSiblingNode('b1', 'Quick Sibling')
      api.addEdge({ source: 'r1', target: 'n-extra', label: 'link' })
      api.updateEdge('e1', { label: 'owns', relationship_label: 'owns' })
      api.selectNode('b1')
      api.startEditing('b1')
      api.stopEditing()
      api.setViewMode('outline')
      api.deleteEdge('e2')
    })
    expect(api.viewMode).toBe('outline')
    expect(api.canUndo).toBe(true)

    act(() => {
      api.undo()
    })
    expect(api.canRedo).toBe(true)
    act(() => {
      api.redo()
    })
    act(() => {
      api.deleteBranch('b1')
    })
    expect(api.nodes.some((n) => n.id === 'b1')).toBe(false)
    act(() => {
      api.clearSelectedNode()
      api.deleteNode('r1') // root cannot be deleted
      api.reconnectEdge({ id: 'e1' }, { source: 'r1', target: 'c1' })
    })
    expect(api.nodes.some((n) => n.id === 'r1')).toBe(true)

    // Cover fallback UUID generation when crypto.randomUUID is unavailable
    const origCrypto = globalThis.crypto
    Object.defineProperty(globalThis, 'crypto', { value: {}, configurable: true })
    act(() => {
      api.addChildNode('r1', 'Fallback UUID Child')
    })
    Object.defineProperty(globalThis, 'crypto', { value: origCrypto, configurable: true })
  })

  it('useCanvasViewport captures and restores viewport with debounce', () => {
    vi.useFakeTimers()
    const onViewportChange = vi.fn()
    const flowApiRef = {
      current: {
        getViewport: vi.fn(() => ({ x: 12, y: 34, zoom: 1.2 })),
        setViewport: vi.fn(),
        fitView: vi.fn(),
      },
    }
    let hook
    function Harness() {
      hook = useCanvasViewport({
        initialViewport: { x: 0, y: 0, zoom: 1 },
        flowApiRef,
        onViewportChange,
      })
      return null
    }
    render(<Harness />)
    act(() => {
      vi.advanceTimersByTime(60)
    })
    expect(flowApiRef.current.fitView).toHaveBeenCalled()
    expect(flowApiRef.current.setViewport).toHaveBeenCalledWith({ x: 0, y: 0, zoom: 1 })

    act(() => {
      hook.capture()
      hook.capture()
      vi.advanceTimersByTime(510)
    })
    expect(onViewportChange).toHaveBeenCalledTimes(1)
    expect(onViewportChange).toHaveBeenCalledWith({ x: 12, y: 34, zoom: 1.2 })
  })

  it('useCommentsChat and commentsChatReducer cover comments, chat messages, polling, confirm/dismiss, and rollbacks', async () => {
    // Reducer coverage
    let st = commentsChatReducer(INITIAL_COMMENTS_CHAT_STATE, { type: 'TOGGLE_CHAT' })
    expect(st.isChatOpen).toBe(true)
    st = commentsChatReducer(st, { type: 'OPEN_CHAT_FOR_NODE', payload: 'n1' })
    expect(st.activeCommentNodeId).toBe('n1')
    st = commentsChatReducer(st, {
      type: 'UPDATE_MESSAGE',
      payload: { id: 'm1', content: 'x' },
    })
    st = commentsChatReducer(
      { ...st, messages: [{ id: 'm1', metadata: '{bad-json' }] },
      { type: 'UPDATE_MESSAGE_CONFIRMATION', payload: { messageId: 'm1', isConfirmed: false } },
    )
    expect(st.messages[0].metadata.execution_status).toBe('dismissed')
    st = commentsChatReducer(
      { ...st, proposedActions: [{ id: 'a1' }] },
      { type: 'APPLY_PROPOSED_ACTION', payload: { id: 'a1' } },
    )
    expect(st.proposedActions).toHaveLength(0)
    st = commentsChatReducer(st, { type: 'UNKNOWN_ACTION' })
    expect(st).toBeTruthy()

    // Hook async flows
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    vi.spyOn(mindMapService, 'getNodeComments').mockResolvedValueOnce([
      { id: 'c1', node_id: 'n1', content: 'Existing', status: 'open', user_id: 'abcdef12' },
    ])
    vi.spyOn(mindMapService, 'createNodeComment')
      .mockResolvedValueOnce({ id: 'c2', node_id: 'n1', content: 'Saved', status: 'open' })
      .mockRejectedValueOnce(new Error('save fail'))
    vi.spyOn(mindMapService, 'updateNodeComment').mockRejectedValueOnce(new Error('upd fail'))
    vi.spyOn(mindMapService, 'deleteNodeComment').mockRejectedValueOnce(new Error('del fail'))
    vi.spyOn(mindMapService, 'getChatHistory').mockResolvedValue({
      messages: [{ id: 'h1', role: 'assistant', content: 'History' }],
    })
    vi.spyOn(mindMapService, 'sendChatMessage')
      .mockResolvedValueOnce({ chat_turn: { id: 'a1', role: 'assistant', content: 'Reply' } })
      .mockRejectedValueOnce(new Error('chat fail'))
      .mockResolvedValueOnce({ ok: true })
    vi.spyOn(mindMapService, 'confirmProposedAction')
      .mockResolvedValueOnce({ updated_message: { metadata: { execution_status: 'applied' } } })
      .mockRejectedValueOnce(new Error('confirm fail'))
      .mockResolvedValueOnce({ updated_message: { metadata: { execution_status: 'dismissed' } } })
      .mockRejectedValueOnce(new Error('dismiss fail'))

    let chat
    function Harness() {
      chat = useCommentsChat({ mapId: 'm1', activeNodeId: 'n1' })
      return null
    }
    render(<Harness />)

    await waitFor(() => expect(chat.commentsByNodeId.n1).toHaveLength(1))

    await act(async () => {
      await chat.addComment('n1', 'Saved')
      await chat.addComment('n1', 'Will rollback')
    })
    expect(chat.commentsByNodeId.n1.some((c) => c.id === 'c2')).toBe(true)

    await act(async () => {
      await chat.resolveComment('n1', 'c1')
      await chat.deleteComment('n1', 'c1')
    })

    await act(async () => {
      await chat.sendChatMessage('Hi', { id: 'n1', label: 'Node 1' })
      await chat.sendChatMessage('Fail')
    })
    expect(chat.chatError).toBe('chat fail')

    await act(async () => {
      chat.retryLastMessage()
    })

    await act(async () => {
      chat.openChatForNode('n1')
      await chat.confirmAction('a1', { type: 'expand' })
      await chat.confirmAction('a1', { type: 'expand' })
      await chat.dismissAction('a1')
      await chat.dismissAction('a1')
      chat.applyProposedAction({ id: 'pa1' })
      chat.applyProposedAction(null)
    })

    // Cover sendChatMessage with job_id polling (completed & failed)
    vi.spyOn(mindMapService, 'sendChatMessage')
      .mockResolvedValueOnce({ job_id: 'chat-j1' })
      .mockResolvedValueOnce({ job_id: 'chat-j2' })
    vi.spyOn(mindMapService, 'pollJobStatus')
      .mockResolvedValueOnce({ status: 'completed' })
      .mockResolvedValueOnce({ status: 'failed', error_message: 'Job failed' })
    await act(async () => {
      await chat.sendChatMessage('Async complete')
      await chat.sendChatMessage('Async fail')
    })
    expect(chat.chatError).toBe('Job failed')

    warnSpy.mockRestore()
    errSpy.mockRestore()
  })

  it('useExportHistory and useSaveStatus cover remaining branches', async () => {
    let st = exportHistoryReducer(INITIAL_EXPORT_HISTORY_STATE, {
      type: 'SET_EXPORTING',
      payload: true,
    })
    expect(st.isExporting).toBe(true)
    st = exportHistoryReducer(st, { type: 'SET_EXPORT_PROGRESS', payload: 50 })
    expect(st.exportProgress).toBe(50)
    st = exportHistoryReducer(st, { type: 'UNKNOWN' })
    expect(st).toBeTruthy()

    if (!URL.createObjectURL) URL.createObjectURL = vi.fn(() => 'blob:x')
    else vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:x')
    if (!URL.revokeObjectURL) URL.revokeObjectURL = vi.fn()
    else vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    vi.spyOn(mindMapService, 'getSnapshots')
      .mockResolvedValueOnce([{ id: 's1' }])
      .mockRejectedValueOnce(new Error('load err'))
    vi.spyOn(mindMapService, 'restoreSnapshot')
      .mockResolvedValueOnce({ snapshot_data: { nodes: [], edges: [] }, new_version: 2 })
      .mockRejectedValueOnce(new Error('restore err'))
    vi.spyOn(mindMapService, 'deleteSnapshot')
      .mockResolvedValueOnce({ ok: true })
      .mockRejectedValueOnce(new Error('delete err'))

    const onRestoreGraph = vi.fn()
    let exp
    function Harness() {
      exp = useExportHistory({ mapId: 'm1', mapTitle: 'Test', onRestoreGraph })
      return null
    }
    render(<Harness />)

    act(() => {
      exp.openExport()
      exp.executeJsonExport('Test', [], [])
      exp.closeExport()
    })

    await act(async () => {
      await exp.openHistory()
      await exp.loadSnapshots('m1')
      await exp.restoreSnapshot('m1', 's1')
      await exp.deleteSnapshot('m1', 's1')
      exp.closeHistory()
    })
    expect(onRestoreGraph).toHaveBeenCalled()

    await expect(exp.restoreSnapshot('m1', 's1')).rejects.toThrow('restore err')
    await expect(exp.deleteSnapshot('m1', 's1')).rejects.toThrow('delete err')

    // useSaveStatus retry & debounced scheduleSave
    vi.useFakeTimers()
    const saveFn = vi.fn().mockResolvedValueOnce('ok')
    let saveHook
    function SaveHarness() {
      saveHook = useSaveStatus(saveFn, { debounceMs: 50 })
      return null
    }
    render(<SaveHarness />)

    act(() => {
      saveHook.scheduleSave()
      expect(saveHook.hasPendingSave()).toBe(true)
      vi.advanceTimersByTime(60)
    })
    await act(async () => {
      await saveHook.retry()
    })
    expect(saveFn).toHaveBeenCalledTimes(2)
  })
})
