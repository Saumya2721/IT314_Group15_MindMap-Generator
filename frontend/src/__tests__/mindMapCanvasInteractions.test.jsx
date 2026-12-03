// @vitest-environment jsdom

import React, { useState } from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MindMapCanvas } from '../components/canvas/MindMapCanvas'

const renderer = vi.hoisted(() => ({ props: null, api: {} }))

vi.mock('@xyflow/react', () => ({
  ReactFlow: (props) => {
    renderer.props = props
    return <div aria-label="Flow graph">{props.children}</div>
  },
  Background: () => null,
  Controls: () => null,
  MiniMap: () => null,
  Handle: () => null,
  Position: { Left: 'left', Right: 'right', Top: 'top', Bottom: 'bottom' },
  MarkerType: { ArrowClosed: 'arrowclosed' },
  ReactFlowProvider: ({ children }) => children,
  useReactFlow: () => renderer.api,
  useNodesState: useState,
  useEdgesState: useState,
  getNodesBounds: () => ({ x: 12, y: 24, width: 100, height: 200 }),
}))

const rawNodes = [
  { id: 'root', label: 'Root', node_type: 'root', pos_x: 10, pos_y: 20 },
  { id: 'a', label: 'Energy', description: 'Transfer', node_type: 'branch', pos_x: 103, pos_y: 20 },
  { id: 'b', label: 'Growth', node_type: 'concept', pos_x: 200, pos_y: 20 },
]
const rawEdges = [{ id: 'e', source_node_id: 'root', target_node_id: 'a' }]

beforeEach(() => {
  renderer.props = null
  renderer.api = {
    getNodes: vi.fn().mockReturnValue([]),
    getViewport: vi.fn().mockReturnValue({ x: 10, y: 20, zoom: 1.5 }),
    fitBounds: vi.fn().mockResolvedValue(undefined),
    setViewport: vi.fn(),
    setCenter: vi.fn(),
  }
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

it('shows the empty state and reflects new nodes and edges when graph inputs change', () => {
  const { rerender } = render(<MindMapCanvas />)
  expect(screen.getByText('No synthesized knowledge graph yet')).toBeTruthy()
  rerender(<MindMapCanvas initialNodes={rawNodes} rawEdges={rawEdges} />)
  expect(screen.getByLabelText('Flow graph')).toBeTruthy()
  expect(renderer.props.nodes.map((n) => n.id)).toEqual(['root', 'a', 'b'])
  expect(renderer.props.edges[0]).toMatchObject({ id: 'e', source: 'root', target: 'a' })
  rerender(<MindMapCanvas rawNodes={rawNodes.slice(0, 1)} />)
  expect(renderer.props.nodes.map((n) => n.id)).toEqual(['root'])
  expect(renderer.props.edges).toEqual([])
})

it('normalizes selection and drag data and routes node keyboard commands', () => {
  const actions = {
    onNodeSelect: vi.fn(),
    onPaneClick: vi.fn(),
    onNodePositionChange: vi.fn(),
    onDeleteNode: vi.fn(),
    onAddChild: vi.fn(),
    onAddSibling: vi.fn(),
    onStartEditing: vi.fn(),
    onClearToast: vi.fn(),
    onEdgeClick: vi.fn(),
  }
  const { container, rerender } = render(
    <MindMapCanvas rawNodes={rawNodes} rawEdges={rawEdges} toastMessage="Saved" {...actions} />,
  )
  const canvas = container.querySelector('#mindmap-canvas-export')
  const branch = renderer.props.nodes.find((n) => n.id === 'a')
  fireEvent.keyDown(canvas, { key: 'Delete' })
  expect(actions.onDeleteNode).not.toHaveBeenCalled()
  act(() => renderer.props.onNodeClick({}, branch))
  expect(actions.onNodeSelect).toHaveBeenCalledWith(
    expect.objectContaining({
      id: 'a',
      title: 'Energy',
      description: 'Transfer',
      incomingEdges: expect.any(Array),
    }),
  )
  fireEvent.keyDown(canvas, { key: 'Backspace' })
  fireEvent.keyDown(canvas, { key: 'Tab' })
  fireEvent.keyDown(canvas, { key: 'Enter' })
  expect(actions.onDeleteNode).toHaveBeenCalledWith('a')
  expect(actions.onAddChild).toHaveBeenCalledWith('a')
  expect(actions.onAddSibling).toHaveBeenCalledWith('a')
  const field = document.createElement('textarea')
  canvas.appendChild(field)
  fireEvent.keyDown(field, { key: 'Delete' })
  field.remove()
  expect(actions.onDeleteNode).toHaveBeenCalledOnce()
  act(() => {
    renderer.props.onNodeDragStop({}, { ...branch, position: { x: 123.6, y: 42.2 } })
    renderer.props.onNodeDragStop({}, null)
    renderer.props.onNodeDoubleClick({}, branch)
    renderer.props.onPaneClick()
  })
  expect(actions.onNodePositionChange).toHaveBeenCalledExactlyOnceWith('a', 124, 42)
  expect(actions.onStartEditing).toHaveBeenCalledWith('a')
  expect(actions.onPaneClick).toHaveBeenCalledOnce()
  expect(renderer.props.onEdgeClick).toBe(actions.onEdgeClick)
  fireEvent.keyDown(canvas, { key: 'Delete' })
  expect(actions.onDeleteNode).toHaveBeenCalledOnce()
  fireEvent.click(screen.getByRole('button', { name: 'Dismiss toast' }))
  expect(actions.onClearToast).toHaveBeenCalledOnce()
  rerender(<MindMapCanvas rawNodes={rawNodes} selectedNode={rawNodes[2]} {...actions} />)
  fireEvent.keyDown(canvas, { key: 'Tab' })
  expect(actions.onAddChild).toHaveBeenLastCalledWith('b')
})

it('rejects invalid links and reconnects existing edges without treating them as duplicates', () => {
  vi.useFakeTimers()
  const onConnect = vi.fn()
  const onReconnect = vi.fn()
  const onToast = vi.fn()
  render(
    <MindMapCanvas
      rawNodes={rawNodes}
      rawEdges={rawEdges}
      {...{ onConnect, onReconnect, onToast }}
    />,
  )
  const invalid = { source: 'a', target: 'a' }
  const accepted = { source: 'a', target: 'b' }
  const existing = { source: 'root', target: 'a' }
  expect(renderer.props.isValidConnection(invalid)).toBe(false)
  act(() => renderer.props.onConnectEnd())
  expect(onToast).toHaveBeenLastCalledWith(expect.stringMatching(/itself/))
  expect(renderer.props.isValidConnection(invalid)).toBe(false)
  act(() => vi.advanceTimersByTime(700))
  act(() => renderer.props.onConnectEnd())
  expect(onToast).toHaveBeenCalledOnce()
  expect(renderer.props.isValidConnection(accepted)).toBe(true)
  act(() => {
    renderer.props.onConnect(invalid)
    renderer.props.onConnect(accepted)
    renderer.props.onReconnect({ id: 'e' }, invalid)
    renderer.props.onReconnect({ id: 'e' }, existing)
  })
  expect(onToast).toHaveBeenCalledTimes(3)
  expect(onConnect).toHaveBeenCalledExactlyOnceWith(accepted)
  expect(onReconnect).toHaveBeenCalledExactlyOnceWith({ id: 'e' }, existing)
})

it('fits exported content and restores or centers the viewport through the renderer', async () => {
  vi.useFakeTimers()
  const flowApiRef = { current: null }
  const onViewportChange = vi.fn()
  const { rerender } = render(
    <MindMapCanvas
      rawNodes={rawNodes}
      flowApiRef={flowApiRef}
      onViewportChange={onViewportChange}
    />,
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(550)
  })
  expect(onViewportChange).toHaveBeenCalledWith({ x: 10, y: 20, zoom: 1.5 })
  await flowApiRef.current.fitAllNodes()
  expect(renderer.api.fitBounds).not.toHaveBeenCalled()
  renderer.api.getNodes.mockReturnValue(rawNodes)
  await flowApiRef.current.fitAllNodes()
  expect(renderer.api.fitBounds).toHaveBeenCalledWith(
    { x: -68, y: -56, width: 260, height: 360 },
    { duration: 0 },
  )
  flowApiRef.current.setViewport({ x: 2, y: 3, zoom: 1 })
  expect(renderer.api.setViewport).toHaveBeenLastCalledWith({ x: 2, y: 3, zoom: 1 })
  flowApiRef.current.setCenter(20, 30, { zoom: 2 })
  expect(renderer.api.setCenter).toHaveBeenCalledWith(20, 30, { zoom: 2 })
  renderer.api.setCenter = undefined
  rerender(<MindMapCanvas rawNodes={rawNodes} flowApiRef={flowApiRef} />)
  flowApiRef.current.setCenter(20, 30)
  expect(renderer.api.setViewport).toHaveBeenLastCalledWith({
    x: window.innerWidth / 2 - 30,
    y: window.innerHeight / 2 - 45,
    zoom: 1.5,
  })
})
