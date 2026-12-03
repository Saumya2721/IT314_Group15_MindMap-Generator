// @vitest-environment jsdom

import React from 'react'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { NodeInspector } from '../components/canvas/NodeInspector'
import { BranchNode } from '../components/canvas/nodes/BranchNode'
import { ConceptNode } from '../components/canvas/nodes/ConceptNode'
import { RootNode } from '../components/canvas/nodes/RootNode'

vi.mock('@xyflow/react', () => ({
  Handle: ({ id }) => <span data-testid={id} />,
  Position: { Left: 'left', Right: 'right', Top: 'top', Bottom: 'bottom' },
}))

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

const branch = {
  id: 'branch',
  title: 'Food webs',
  description: 'Ecology overview',
  type: 'branch',
  incomingEdges: [{ id: 'parent' }],
  outgoingEdges: [{ id: 'leaf' }],
}

it('commits changed title and description and emits branch actions for the selected concept', () => {
  const actions = {
    onUpdateLabel: vi.fn(),
    onUpdateDescription: vi.fn(),
    onAddChild: vi.fn(),
    onAddSibling: vi.fn(),
    onDeleteNode: vi.fn(),
    onStartAddEdge: vi.fn(),
    onClose: vi.fn(),
    onRegenerateBranch: vi.fn(),
  }
  const { rerender } = render(<NodeInspector selectedNode={branch} {...actions} />)
  const title = screen.getByRole('textbox', { name: 'Edit node title' })
  const description = screen.getByRole('textbox', { name: 'Edit node description' })
  fireEvent.change(title, { target: { value: ' ' } })
  fireEvent.blur(title)
  expect(actions.onUpdateLabel).not.toHaveBeenCalled()
  title.focus()
  fireEvent.change(title, { target: { value: '  Forest ecology  ' } })
  fireEvent.keyDown(title, { key: 'Enter' })
  expect(actions.onUpdateLabel).toHaveBeenCalledExactlyOnceWith('branch', 'Forest ecology')
  fireEvent.blur(description)
  expect(actions.onUpdateDescription).not.toHaveBeenCalled()
  fireEvent.change(description, { target: { value: '' } })
  fireEvent.blur(description)
  expect(actions.onUpdateDescription).toHaveBeenCalledExactlyOnceWith('branch', '')

  for (const [label, name] of [
    [/Add Child Concept/, 'onAddChild'],
    [/Add Sibling Concept/, 'onAddSibling'],
    [/Add Edge/, 'onStartAddEdge'],
    [/Delete Node/, 'onDeleteNode'],
  ]) {
    fireEvent.click(screen.getByRole('button', { name: label }))
    expect(actions[name]).toHaveBeenCalledExactlyOnceWith('branch')
  }
  const instruction = screen.getByPlaceholderText(/Steering instruction/)
  fireEvent.change(instruction, { target: { value: 'Add decomposers' } })
  fireEvent.click(screen.getByRole('button', { name: /Regenerate Branch/ }))
  expect(actions.onRegenerateBranch).toHaveBeenCalledExactlyOnceWith('branch', 'Add decomposers')

  rerender(
    <NodeInspector selectedNode={branch} isRegenerating regenerationProgress={2.2} {...actions} />,
  )
  expect(screen.getByText('2%')).toBeTruthy()
  expect(screen.getByRole('button', { name: /Regenerating Branch/ }).disabled).toBe(true)
  expect(instruction.disabled).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: 'Close inspector' }))
  expect(actions.onClose).toHaveBeenCalledOnce()
  rerender(<NodeInspector selectedNode={{ id: 'root', type: 'rootNode' }} {...actions} />)
  expect(screen.getByText('Central Theme')).toBeTruthy()
  expect(screen.queryByRole('button', { name: /Delete Node/ })).toBeNull()
  expect(screen.queryByRole('button', { name: /Add Sibling Concept/ })).toBeNull()
  rerender(<NodeInspector selectedNode={null} />)
  expect(screen.queryByRole('complementary')).toBeNull()
})

it('filters comments and sends trimmed new comments to the selected concept', () => {
  const onAddComment = vi.fn()
  const onResolveComment = vi.fn()
  const comments = [
    { id: 'active', text: 'Check the title', author: 'Ada', createdAt: 'Yesterday' },
    { id: 'done', text: 'Checked the citations', resolved: true },
  ]
  const { rerender } = render(
    <NodeInspector selectedNode={branch} {...{ comments, onAddComment, onResolveComment }} />,
  )
  fireEvent.click(screen.getByRole('button', { name: 'Open (1)' }))
  expect(screen.getByText('Check the title')).toBeTruthy()
  expect(screen.queryByText('Checked the citations')).toBeNull()
  fireEvent.click(screen.getByTitle('Mark as resolved'))
  expect(onResolveComment).toHaveBeenCalledWith('branch', 'active')
  fireEvent.click(screen.getByRole('button', { name: 'Resolved (1)' }))
  expect(screen.queryByText('Check the title')).toBeNull()
  expect(screen.getByText('Checked the citations')).toBeTruthy()
  fireEvent.click(screen.getByTitle('Reopen comment'))
  expect(onResolveComment).toHaveBeenLastCalledWith('branch', 'done')
  rerender(
    <NodeInspector
      selectedNode={branch}
      comments={comments.slice(0, 1)}
      onAddComment={onAddComment}
    />,
  )
  expect(screen.getByText('No resolved comments.')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'All (1)' }))
  const input = screen.getByPlaceholderText(/Add a comment/)
  fireEvent.submit(input.form)
  expect(onAddComment).not.toHaveBeenCalled()
  fireEvent.change(input, { target: { value: '  Review examples  ' } })
  fireEvent.submit(input.form)
  expect(onAddComment).toHaveBeenCalledExactlyOnceWith('branch', 'Review examples')
  expect(input.value).toBe('')
})

it('normalizes source records and reveals the attribution links and tooltip', () => {
  vi.useFakeTimers()
  const wiki = 'https://en.wikipedia.org/wiki/Ecology'
  const arxiv = 'https://arxiv.org/abs/2401.00001'
  const sources = [
    wiki,
    'seed',
    'general',
    'ctx:4',
    'A paper (' + arxiv + ')',
    arxiv,
    'https://example.test/source',
    'Workshop notes',
    { title: 'Object seed', kind: 'seed' },
    { url: arxiv },
    { label: 'Report' },
    'http://[broken',
    null,
    42,
  ]
  const { rerender } = render(<NodeInspector selectedNode={{ ...branch, sources }} />)
  expect(screen.getByText('Grounded Sources (12)')).toBeTruthy()
  expect(screen.getByText('Uploaded Seed Material')).toBeTruthy()
  expect(screen.getByText('Context Citation (ctx:4)')).toBeTruthy()
  expect(screen.getByText('A paper')).toBeTruthy()
  expect(screen.getByText('Workshop notes')).toBeTruthy()
  expect(screen.getByText('Object seed')).toBeTruthy()
  const badge = screen.getByRole('img', { name: /Source: Wikipedia/ })
  fireEvent.mouseEnter(badge)
  act(() => vi.advanceTimersByTime(300))
  const tooltip = screen.getByRole('tooltip')
  expect(within(tooltip).getByText('— en.wikipedia.org/wiki/Ecology')).toBeTruthy()
  const clickWithoutNavigation = (e) => e.preventDefault()
  const link = screen.getByRole('link', { name: 'Open source: ' + wiki })
  const license = screen.getByRole('link', { name: /Creative Commons/ })
  link.addEventListener('click', clickWithoutNavigation)
  license.addEventListener('click', clickWithoutNavigation)
  fireEvent.click(link)
  fireEvent.click(license)
  expect(license.getAttribute('href')).toBe('https://creativecommons.org/licenses/by-sa/4.0/')
  fireEvent.mouseLeave(badge)
  expect(screen.queryByRole('tooltip')).toBeNull()
  rerender(
    <NodeInspector
      selectedNode={{ ...branch, node_data: { sources: { label: 'Legacy attribution' } } }}
    />,
  )
  expect(screen.getByText('Grounded Sources (1)')).toBeTruthy()
  expect(screen.getByText('Legacy attribution')).toBeTruthy()
})

it.each([
  [RootNode, 'Central Concept'],
  [BranchNode, 'Thematic Branch'],
  [ConceptNode, 'Concept Node'],
])('supports keyboard and blur editing for %s', (Node, defaultLabel) => {
  const onStartEditing = vi.fn()
  const onSaveLabel = vi.fn()
  const onCancelEditing = vi.fn()
  const data = {
    label: 'A concept',
    description: 'Details',
    onStartEditing,
    onSaveLabel,
    onCancelEditing,
  }
  const parent = vi.fn()
  const view = (nodeData) => (
    <div onClick={parent} onDoubleClick={parent} onPointerDown={parent} onKeyDown={parent}>
      <Node id="node" data={nodeData} selected />
    </div>
  )
  const { rerender } = render(view(data))
  expect(screen.getByText('Details')).toBeTruthy()
  fireEvent.doubleClick(screen.getByText('A concept'))
  expect(onStartEditing).toHaveBeenCalledExactlyOnceWith('node')
  rerender(view({ ...data, isEditing: true }))
  const field = screen.getByRole('textbox')
  fireEvent.pointerDown(field)
  fireEvent.click(field)
  fireEvent.doubleClick(field)
  fireEvent.change(field, { target: { value: '  Renamed concept  ' } })
  fireEvent.keyDown(field, { key: 'Enter' })
  expect(onSaveLabel).toHaveBeenCalledExactlyOnceWith('node', 'Renamed concept')
  fireEvent.change(field, { target: { value: '' } })
  fireEvent.keyDown(field, { key: 'Enter' })
  fireEvent.blur(field)
  expect(onCancelEditing).toHaveBeenCalledTimes(2)
  fireEvent.keyDown(field, { key: 'Escape' })
  expect(field.value).toBe('A concept')
  expect(onCancelEditing).toHaveBeenCalledTimes(3)
  fireEvent.blur(field)
  expect(onSaveLabel).toHaveBeenLastCalledWith('node', 'A concept')
  expect(parent).not.toHaveBeenCalled()
  rerender(view(undefined))
  expect(screen.getByText(defaultLabel)).toBeTruthy()
})
