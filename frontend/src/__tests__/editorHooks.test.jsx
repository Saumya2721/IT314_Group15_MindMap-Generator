// @vitest-environment jsdom
import { act, cleanup, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useCanvasState } from '../components/canvas/useCanvasState'
import { useCommentsChat } from '../components/canvas/useCommentsChat'
import { useExportHistory } from '../components/canvas/useExportHistory'
import { mindMapService } from '../services/mindMapService'

vi.mock('../services/mindMapService', () => ({
  mindMapService: {
    getNodeComments: vi.fn(),
    createNodeComment: vi.fn(),
    updateNodeComment: vi.fn(),
    deleteNodeComment: vi.fn(),
    getChatHistory: vi.fn(),
    sendChatMessage: vi.fn(),
    pollJobStatus: vi.fn(),
    confirmProposedAction: vi.fn(),
    getSnapshots: vi.fn(),
    deleteSnapshot: vi.fn(),
    restoreSnapshot: vi.fn(),
  },
}))

const mapId = 'map-1'
const nodeId = 'node-1'
const assistant = {
  id: 'message-a',
  role: 'assistant',
  content: 'A tree is a connected acyclic graph.',
}

beforeEach(() => vi.resetAllMocks())
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('canvas state hook', () => {
  it('exposes editor actions and publishes the reducer result after each change', () => {
    const { result } = renderHook(() => useCanvasState({ initialViewMode: 'outline' }))
    expect(result.current.viewMode).toBe('outline')
    act(() => {
      result.current.setGraphData({
        nodes: [
          { id: 'r', node_type: 'root', label: 'Root' },
          { id: 'a', label: 'Branch' },
        ],
        edges: [{ id: 'ra', source_node_id: 'r', target_node_id: 'a' }],
      })
      result.current.setViewMode('canvas')
    })
    act(() => {
      result.current.selectNode('a')
      result.current.startEditing('a')
      result.current.updateNodeLabel('a', 'Updated')
      result.current.updateNodePosition('a', 50, 80)
      result.current.updateNode('a', { description: 'Topic' })
    })
    expect(result.current.selectedNode).toMatchObject({
      id: 'a',
      label: 'Updated',
      description: 'Topic',
      pos_x: 50,
      pos_y: 80,
    })
    expect(result.current.editingNodeId).toBeNull()
    act(() => result.current.undo())
    expect(result.current.nodes.find((node) => node.id === 'a').description).toBeUndefined()
    expect(result.current.canRedo).toBe(true)
    act(() => result.current.redo())
    expect(result.current.nodes.find((node) => node.id === 'a').description).toBe('Topic')
    act(() => {
      result.current.selectNode(result.current.nodes[1])
      result.current.startEditing('a')
      result.current.stopEditing()
      result.current.clearSelectedNode()
    })
    expect(result.current.selectedNode).toBeNull()
    expect(result.current.editingNodeId).toBeNull()
  })

  it('creates children and siblings, reconnects an edge and removes a branch', () => {
    const { result } = renderHook(() =>
      useCanvasState({ initialNodes: [{ id: 'r', node_type: 'root' }] }),
    )
    act(() => result.current.addChildNode('r', 'First branch'))
    const branch = result.current.selectedNode
    act(() => result.current.addSiblingNode(branch.id, { label: 'Second branch' }))
    const sibling = result.current.selectedNode
    act(() => {
      result.current.addNode({ id: 'leaf' })
      result.current.addNode({ id: 'other-leaf' })
      result.current.addEdge({ id: 'to-leaf', source: branch.id, target: 'leaf' })
      result.current.reconnectEdge('to-leaf', { source: branch.id, target: 'other-leaf' })
      result.current.updateEdge('to-leaf', { label: 'connects' })
    })
    expect(result.current.edges.find(({ id }) => id === 'to-leaf')).toMatchObject({
      source_node_id: branch.id,
      target_node_id: 'other-leaf',
      label: 'connects',
    })
    act(() => {
      result.current.deleteEdge('to-leaf')
      result.current.deleteNode('leaf')
      result.current.deleteBranch(sibling.id)
    })
    expect(result.current.nodes.map(({ id }) => id)).toEqual(['r', branch.id, 'other-leaf'])
    expect(result.current.edges).toHaveLength(1)
  })
})

describe('node comments', () => {
  it('loads comments on selection, replaces the optimistic comment, then resolves and deletes it', async () => {
    mindMapService.getNodeComments.mockResolvedValue([
      {
        id: 'initial',
        node_id: nodeId,
        content: 'Context',
        status: 'resolved',
        user_id: 'abcd-1234',
      },
    ])
    const { result } = renderHook(() => useCommentsChat({ mapId, activeNodeId: nodeId }))
    await waitFor(() => expect(result.current.commentsByNodeId[nodeId]).toHaveLength(1))
    expect(result.current.commentsByNodeId[nodeId][0]).toMatchObject({
      author: 'User abcd-1',
      resolved: true,
      text: 'Context',
    })
    mindMapService.createNodeComment.mockResolvedValue({
      id: 'saved',
      node_id: nodeId,
      content: 'Question',
      resolved: false,
      author_name: 'Ada',
    })
    await act(async () => result.current.addComment(nodeId, ' Question '))
    expect(mindMapService.createNodeComment).toHaveBeenCalledWith(mapId, nodeId, 'Question')
    expect(result.current.commentsByNodeId[nodeId].at(-1)).toMatchObject({
      id: 'saved',
      text: 'Question',
      author: 'Ada',
    })
    await act(async () => result.current.resolveComment(nodeId, 'saved'))
    expect(mindMapService.updateNodeComment).toHaveBeenCalledWith(mapId, nodeId, 'saved', {
      resolved: true,
      status: 'resolved',
    })
    expect(result.current.commentsByNodeId[nodeId].at(-1).resolved).toBe(true)
    await act(async () => result.current.deleteComment(nodeId, 'saved'))
    expect(mindMapService.deleteNodeComment).toHaveBeenCalledWith(mapId, nodeId, 'saved')
    expect(result.current.commentsByNodeId[nodeId].map(({ id }) => id)).toEqual(['initial'])
  })

  it('rolls back each optimistic comment change after a server rejection', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const serverError = new Error('Request failed')
    mindMapService.getNodeComments.mockResolvedValue([
      { id: 'initial', node_id: nodeId, content: 'Context', resolved: false },
    ])
    mindMapService.createNodeComment.mockRejectedValue(serverError)
    mindMapService.updateNodeComment.mockRejectedValue(serverError)
    mindMapService.deleteNodeComment.mockRejectedValue(serverError)
    const { result } = renderHook(() => useCommentsChat({ mapId }))
    await act(async () => result.current.loadCommentsForNode(nodeId))
    const before = result.current.commentsByNodeId[nodeId]
    await act(async () => result.current.addComment(nodeId, ' Will fail '))
    expect(result.current.commentsByNodeId[nodeId]).toEqual(before)
    await act(async () => result.current.resolveComment(nodeId, 'initial'))
    expect(result.current.commentsByNodeId[nodeId]).toEqual(before)
    await act(async () => result.current.deleteComment(nodeId, 'initial'))
    expect(result.current.commentsByNodeId[nodeId]).toEqual(before)
  })

  it('maintains temporary comments without a map and skips blank input', async () => {
    const { result } = renderHook(() => useCommentsChat())
    expect(await result.current.addComment(nodeId, '  ')).toBeNull()
    await act(async () => result.current.addComment(nodeId, 'Local note'))
    const comment = result.current.commentsByNodeId[nodeId][0]
    expect(comment.id).toMatch(/^temp-/)
    await act(async () => result.current.deleteComment(nodeId, comment.id))
    expect(result.current.commentsByNodeId[nodeId]).toEqual([])
    expect(mindMapService.createNodeComment).not.toHaveBeenCalled()
    expect(mindMapService.deleteNodeComment).not.toHaveBeenCalled()
  })
})

describe('chat and snapshot asynchronous workflows', () => {
  it('polls for the assistant job and loads the persisted transcript after completion', async () => {
    vi.useFakeTimers()
    mindMapService.sendChatMessage.mockResolvedValue({ job_id: 'chat-job' })
    mindMapService.pollJobStatus
      .mockResolvedValueOnce({ status: 'running' })
      .mockResolvedValueOnce({ status: 'completed' })
    mindMapService.getChatHistory.mockResolvedValue({ messages: [assistant] })
    const { result } = renderHook(() => useCommentsChat({ mapId }))
    await act(async () => {
      const sending = result.current.sendChatMessage(' Explain this ', {
        id: nodeId,
        title: 'Tree',
      })
      await vi.advanceTimersByTimeAsync(2000)
      await sending
    })
    expect(mindMapService.sendChatMessage).toHaveBeenCalledWith(
      mapId,
      '[Re: "Tree"] Explain this',
      null,
      nodeId,
    )
    expect(mindMapService.pollJobStatus).toHaveBeenCalledTimes(2)
    expect(mindMapService.getChatHistory).toHaveBeenCalledWith(mapId)
    expect(result.current.messages).toEqual([assistant])
    expect(result.current.isSending).toBe(false)
  })

  it.each([
    [{ status: 'rejected', error_message: 'Queue unavailable' }, 1000, 'Queue unavailable'],
    [{ status: 'running' }, 60000, 'Chat response timed out. Please try again.'],
  ])(
    'releases the send indicator and reports an unfinished chat job',
    async (status, elapsed, error) => {
      vi.useFakeTimers()
      mindMapService.sendChatMessage.mockResolvedValue({ job_id: 'chat-job' })
      mindMapService.pollJobStatus.mockResolvedValue(status)
      const { result } = renderHook(() => useCommentsChat({ mapId }))
      await act(async () => {
        const sending = result.current.sendChatMessage('Explain')
        await vi.advanceTimersByTimeAsync(elapsed)
        await sending
      })
      expect(result.current.chatError).toBe(error)
      expect(result.current.isSending).toBe(false)
    },
  )

  it('retries a failed send and permits confirming and dismissing a persisted proposal', async () => {
    const { result } = renderHook(() => useCommentsChat({ mapId }))
    mindMapService.sendChatMessage
      .mockRejectedValueOnce(new Error('Offline'))
      .mockResolvedValueOnce({ chat_turn: assistant })
    await act(async () => result.current.sendChatMessage('Explain'))
    expect(result.current.chatError).toBe('Offline')
    await act(async () => result.current.retryLastMessage())
    expect(result.current.chatError).toBeNull()
    expect(result.current.messages.at(-1)).toEqual(assistant)
    mindMapService.confirmProposedAction.mockResolvedValue(undefined)
    await act(async () => result.current.confirmAction(assistant.id, { type: 'noop' }))
    expect(result.current.messages.at(-1)).toMatchObject({
      is_confirmed: true,
      metadata: { execution_status: 'applied' },
    })
    await act(async () => result.current.dismissAction(assistant.id))
    expect(result.current.messages.at(-1)).toMatchObject({
      is_confirmed: false,
      metadata: { execution_status: 'dismissed' },
    })
  })

  it('reloads snapshots, restores only once concurrently and propagates the new version', async () => {
    const snapshots = [{ id: 'v1' }, { id: 'v2' }]
    mindMapService.getSnapshots.mockResolvedValue(snapshots)
    let complete
    mindMapService.restoreSnapshot.mockReturnValue(
      new Promise((resolve) => {
        complete = resolve
      }),
    )
    const onRestoreGraph = vi.fn()
    const { result } = renderHook(() => useExportHistory({ mapId, onRestoreGraph }))
    await act(async () => result.current.openHistory())
    expect(result.current.isHistoryOpen).toBe(true)
    expect(result.current.snapshots).toEqual(snapshots)
    let firstRestore
    await act(async () => {
      firstRestore = result.current.restoreSnapshot(mapId, 'v1')
      expect(await result.current.restoreSnapshot(mapId, 'v2')).toBeNull()
    })
    expect(result.current.isRestoring).toBe(true)
    expect(mindMapService.restoreSnapshot).toHaveBeenCalledExactlyOnceWith(mapId, 'v1')
    const restored = { nodes: [{ id: 'n' }], edges: [] }
    await act(async () => {
      complete({ snapshot_data: restored, new_version: 5 })
      expect(await firstRestore).toEqual({ ...restored, version: 5, new_version: 5 })
    })
    expect(onRestoreGraph).toHaveBeenCalledWith({ ...restored, version: 5, new_version: 5 })
    expect(result.current.isRestoring).toBe(false)
    await act(async () => result.current.deleteSnapshot(mapId, 'v1'))
    expect(result.current.snapshots).toEqual([{ id: 'v2' }])
    act(() => result.current.closeHistory())
    expect(result.current.isHistoryOpen).toBe(false)
  })

  it('exposes history and restore errors without leaving loading state active', async () => {
    const { result } = renderHook(() => useExportHistory({ mapId }))
    mindMapService.getSnapshots.mockRejectedValue(new Error('History offline'))
    await act(async () => result.current.openHistory())
    expect(result.current.historyError).toBe('History offline')
    expect(result.current.snapshotsLoading).toBe(false)
    await act(async () => {
      expect(await result.current.loadSnapshots()).toEqual([])
    })
    mindMapService.restoreSnapshot.mockRejectedValue(new Error('Version unavailable'))
    await act(async () => {
      await expect(result.current.restoreSnapshot(mapId, 'v1')).rejects.toThrow(
        'Version unavailable',
      )
    })
    expect(result.current.historyError).toBe('Version unavailable')
    expect(result.current.isRestoring).toBe(false)
    mindMapService.deleteSnapshot.mockRejectedValue(new Error('Delete refused'))
    await act(async () => {
      await expect(result.current.deleteSnapshot(mapId, 'v1')).rejects.toThrow('Delete refused')
    })
    expect(result.current.historyError).toBe('Delete refused')
  })
})
