import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  canvasReducer,
  generateUUID,
  INITIAL_CANVAS_STATE,
} from '../components/canvas/useCanvasState'
import {
  commentsChatReducer,
  INITIAL_COMMENTS_CHAT_STATE,
} from '../components/canvas/useCommentsChat'
import {
  exportHistoryReducer,
  INITIAL_EXPORT_HISTORY_STATE,
} from '../components/canvas/useExportHistory'

afterEach(() => vi.unstubAllGlobals())

function graphState() {
  return {
    ...INITIAL_CANVAS_STATE,
    nodes: [
      { id: 'r', node_type: 'root', label: 'Root', pos_x: 50, pos_y: 80 },
      { id: 'a', node_type: 'branch', label: 'Branch', pos_x: 70, pos_y: 280 },
      { id: 'b', node_type: 'branch', label: 'Other', pos_x: 370, pos_y: 280 },
      { id: 'c', node_type: 'concept', label: 'Leaf', pos_x: 70, pos_y: 480 },
    ],
    edges: [
      { id: 'ra', source_node_id: 'r', target_node_id: 'a' },
      { id: 'rb', source_node_id: 'r', target_node_id: 'b' },
      { id: 'ac', source_node_id: 'a', target_node_id: 'c' },
    ],
  }
}

function applyCanvas(state, type, payload) {
  return canvasReducer(state, { type, payload })
}

describe('canvas topology and editing', () => {
  it('assigns UUIDs with native crypto or the browser fallback', () => {
    const native = vi.fn(() => '45c9a6a2-6798-4f25-8140-e779892a14ba')
    vi.stubGlobal('crypto', { randomUUID: native })
    expect(generateUUID()).toBe('45c9a6a2-6798-4f25-8140-e779892a14ba')
    expect(native).toHaveBeenCalledOnce()
    vi.stubGlobal('crypto', undefined)
    expect(generateUUID()).toMatch(
      /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/,
    )
  })

  it('places new children to the right of existing children on their tier', () => {
    const state = graphState()
    const next = applyCanvas(state, 'ADD_CHILD_NODE', {
      parentId: 'r',
      label: 'Third branch',
      edgeLabel: 'includes',
    })
    expect(next.selectedNode).toMatchObject({
      label: 'Third branch',
      node_type: 'branch',
      pos_x: 670,
      pos_y: 280,
    })
    expect(next.editingNodeId).toBe(next.selectedNode.id)
    expect(next.edges.at(-1)).toMatchObject({
      source_node_id: 'r',
      target_node_id: next.selectedNode.id,
      label: 'includes',
    })
    expect(applyCanvas(state, 'ADD_CHILD_NODE', { parentId: 'missing' })).toBe(state)
    expect(applyCanvas(state, 'ADD_CHILD_NODE', { parentId: 'c' }).selectedNode).toMatchObject({
      node_type: 'concept',
      pos_x: 70,
      pos_y: 680,
    })
  })

  it('attaches siblings to the same parent and prevents a sibling of the root', () => {
    const state = graphState()
    const next = applyCanvas(state, 'ADD_SIBLING_NODE', { refId: 'a', label: 'Third branch' })
    expect(next.selectedNode).toMatchObject({ label: 'Third branch', pos_x: 670, pos_y: 280 })
    expect(next.edges.at(-1)).toMatchObject({
      source_node_id: 'r',
      target_node_id: next.selectedNode.id,
    })
    expect(applyCanvas(state, 'ADD_SIBLING_NODE', { refId: 'r' })).toBe(state)
  })

  it('keeps selected node metadata synchronized when editing and moving it', () => {
    const base = graphState()
    let state = applyCanvas(base, 'SELECT_NODE', base.nodes[1])
    state = applyCanvas(state, 'START_EDITING', 'a')
    expect(state.editingNodeId).toBe('a')
    state = applyCanvas(state, 'UPDATE_NODE_LABEL', { id: 'a', label: ' Updated ' })
    expect(state.editingNodeId).toBeNull()
    expect(state.selectedNode).toMatchObject({ id: 'a', label: 'Updated', title: 'Updated' })
    state = applyCanvas(state, 'UPDATE_NODE_POSITION', { id: 'a', x: '20', y: 35 })
    expect(state.selectedNode).toMatchObject({ pos_x: 20, pos_y: 35 })
    expect(applyCanvas(state, 'UPDATE_NODE_POSITION', { id: 'a', x: 20, y: 35 })).toBe(state)
    state = applyCanvas(state, 'UPDATE_NODE', { id: 'a', patch: { description: 'Details' } })
    expect(state.selectedNode.description).toBe('Details')
    expect(state.nodes.find(({ id }) => id === 'a').description).toBe('Details')
  })

  it('rejects invalid changes and synchronizes the reconnected edge with undo and redo', () => {
    const state = graphState()
    const cyclic = { source: 'c', target: 'a' }
    expect(applyCanvas(state, 'ADD_EDGE', cyclic)).toBe(state)
    const added = applyCanvas(state, 'ADD_EDGE', { id: 'bc', source: 'b', target: 'c' })
    expect(added.edges.at(-1)).toMatchObject({ id: 'bc', source_node_id: 'b', target_node_id: 'c' })
    expect(
      applyCanvas(added, 'RECONNECT_EDGE', {
        oldEdge: 'ac',
        newConnection: { source: 'a', target: 'r' },
      }),
    ).toBe(added)
    const reconnected = applyCanvas(added, 'RECONNECT_EDGE', {
      oldEdge: added.edges[2],
      newConnection: { source: 'a', target: 'b' },
    })
    expect(reconnected.edges[2]).toMatchObject({
      id: 'ac',
      source_node_id: 'a',
      target_node_id: 'b',
    })
    const undo = applyCanvas(reconnected, 'UNDO')
    expect(undo.edges).toEqual(added.edges)
    expect(applyCanvas(undo, 'REDO').edges).toEqual(reconnected.edges)
    const edited = applyCanvas(reconnected, 'UPDATE_EDGE', {
      id: 'ac',
      relationship_label: 'depends on',
      edge_data: { category: 'logic' },
    })
    expect(edited.edges[2]).toMatchObject({
      label: 'depends on',
      relationship_label: 'depends on',
      edge_data: { category: 'logic' },
      data: { category: 'logic', label: 'depends on' },
    })
    expect(applyCanvas(edited, 'DELETE_EDGE', 'ac').edges.some(({ id }) => id === 'ac')).toBe(false)
  })

  it('clears editing and incident edges when deleting a subtree and protects the structural root', () => {
    const state = graphState()
    const editing = { ...state, selectedNode: state.nodes[3], editingNodeId: 'c' }
    expect(applyCanvas(editing, 'DELETE_BRANCH', 'r')).toBe(editing)
    expect(applyCanvas(editing, 'DELETE_NODE', 'r')).toBe(editing)
    const next = applyCanvas(editing, 'DELETE_BRANCH', 'a')
    expect(next.nodes.map(({ id }) => id)).toEqual(['r', 'b'])
    expect(next.edges.map(({ id }) => id)).toEqual(['rb'])
    expect(next.selectedNode).toBeNull()
    expect(next.editingNodeId).toBeNull()
  })

  it('drops old edit history when the editor receives a replacement graph', () => {
    const state = applyCanvas(graphState(), 'DELETE_NODE', 'c')
    const next = applyCanvas(state, 'SET_GRAPH_DATA', { nodes: [{ id: 'new' }] })
    expect(next).toMatchObject({
      nodes: [{ id: 'new' }],
      edges: [],
      past: [],
      future: [],
      selectedNode: null,
    })
    expect(applyCanvas(next, 'UNDO')).toBe(next)
    expect(applyCanvas(next, 'REDO')).toBe(next)
  })
})

describe('optimistic comments and history reducers', () => {
  it('replaces saved comments and drops only rejected temporary entries', () => {
    const original = [{ id: 'existing', resolved: false }, { id: 'temp' }, { id: 'fail' }]
    const state = commentsChatReducer(INITIAL_COMMENTS_CHAT_STATE, {
      type: 'SET_NODE_COMMENTS',
      payload: { nodeId: 'n', comments: original },
    })
    const saved = commentsChatReducer(state, {
      type: 'REPLACE_COMMENT',
      payload: { nodeId: 'n', tempId: 'temp', newComment: { id: 'saved' } },
    })
    const removed = commentsChatReducer(saved, {
      type: 'REMOVE_TEMP_COMMENT',
      payload: { nodeId: 'n', tempId: 'fail' },
    })
    const resolved = commentsChatReducer(removed, {
      type: 'TOGGLE_RESOLVE_COMMENT',
      payload: { nodeId: 'n', commentId: 'existing' },
    })
    expect(resolved.commentsByNodeId.n).toEqual([
      { id: 'existing', resolved: true },
      { id: 'saved' },
    ])
    expect(original).toHaveLength(3)
  })

  it.each([
    ['{"topic":"graphs"}', false, undefined, { topic: 'graphs', execution_status: 'dismissed' }],
    ['broken', true, undefined, { execution_status: 'applied' }],
    [
      { issue: 'retry' },
      null,
      { execution_status: 'conflict' },
      { issue: 'retry', execution_status: 'conflict' },
    ],
  ])(
    'preserves valid message metadata and records confirmation state',
    (input, isConfirmed, metadata, expected) => {
      const state = {
        ...INITIAL_COMMENTS_CHAT_STATE,
        messages: [{ id: 'p', metadata: input }, { id: 'other' }],
      }
      const next = commentsChatReducer(state, {
        type: 'UPDATE_MESSAGE_CONFIRMATION',
        payload: { messageId: 'p', isConfirmed, metadata },
      })
      expect(next.messages).toEqual([
        { id: 'p', metadata: expected, is_confirmed: isConfirmed },
        { id: 'other' },
      ])
    },
  )

  it('removes only the requested snapshot from the currently loaded history', () => {
    const state = exportHistoryReducer(INITIAL_EXPORT_HISTORY_STATE, {
      type: 'SET_SNAPSHOTS',
      payload: [{ id: 'old' }, { id: 'new' }],
    })
    const next = exportHistoryReducer(state, { type: 'DELETE_SNAPSHOT', payload: 'old' })
    expect(next.snapshots).toEqual([{ id: 'new' }])
    expect(state.snapshots).toHaveLength(2)
  })
})
