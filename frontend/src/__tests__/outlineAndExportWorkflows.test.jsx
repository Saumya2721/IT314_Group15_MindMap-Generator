// @vitest-environment jsdom
import React from 'react'
import { act, cleanup, fireEvent, render, renderHook, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import OutlineView, { buildTree } from '../components/canvas/OutlineView'
import { useExportHistory } from '../components/canvas/useExportHistory'
import { mindMapService } from '../services/mindMapService'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

const nodes = ['Course', 'Unit', 'Topic', 'Example', 'Formula', 'Appendix', 'Index', 'Notes'].map(
  (label, i) => ({
    id: String(i + 1),
    label,
    node_type: i === 0 ? 'root' : i === 1 ? 'branch' : 'concept',
    description: label === 'Formula' ? 'v = f * lambda' : 'Summary of ' + label,
  }),
)
const edges = [
  [1, 2],
  [2, 3],
  [3, 4],
  [4, 5],
  [6, 7],
].map(([s, t]) => ({
  source: String(s),
  target: String(t),
  label: 'contains',
}))

it('shows nested topics, secondary outlines and loose notes, and expands individual branches', () => {
  const select = vi.fn()
  const switchView = vi.fn()
  render(
    <OutlineView nodes={nodes} edges={edges} onSelectNode={select} onSwitchToCanvas={switchView} />,
  )
  expect(screen.getByText('v = f * lambda').className).toBe('outline-formula-block')
  expect(screen.getByText('Additional Notes & Free Concepts (1)')).toBeTruthy()
  expect(screen.getByText('Index')).toBeTruthy()
  fireEvent.click(screen.getByText('Notes'))
  expect(select).toHaveBeenCalledWith(nodes[7])
  const row = screen.getByText('Unit').closest('.outline-item-row')
  fireEvent.click(within(row).getByRole('button', { name: 'Collapse' }))
  expect(screen.queryByText('Topic')).toBeNull()
  fireEvent.click(within(row).getByRole('button', { name: 'Expand' }))
  expect(screen.getByText('Topic')).toBeTruthy()
  fireEvent.click(screen.getByText('Collapse All'))
  expect(screen.queryByText('Topic')).toBeNull()
  fireEvent.click(screen.getByText('Expand All'))
  expect(screen.getByText('Formula')).toBeTruthy()
  fireEvent.click(screen.getByText('Switch to Visual Canvas'))
  expect(switchView).toHaveBeenCalledOnce()
})

it('renders an empty outline and allows switching back to the canvas', () => {
  const switchView = vi.fn()
  render(<OutlineView onSwitchToCanvas={switchView} />)
  expect(screen.getByText(/No concepts available/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button'))
  expect(switchView).toHaveBeenCalledOnce()
})

it('picks a stable root for a cyclic preview and truncates the returning edge', () => {
  const preview = [{ id: 'a' }, { id: 'b' }]
  const result = buildTree(preview, [
    { source: 'a', target: 'b' },
    { source: 'b', target: 'a' },
  ])
  expect(result.rootTree.node).toEqual(preview[0])
  expect(result.rootTree.children[0].children).toEqual([])
  expect(result.floatingNodes).toEqual([])
})

it('downloads the current graph as JSON and releases its object URL', async () => {
  const create = vi.fn(() => 'blob:graph')
  const revoke = vi.fn()
  vi.stubGlobal('URL', { createObjectURL: create, revokeObjectURL: revoke })
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () {
    expect(this.download).toBe('course_outline_graph.json')
    expect(this.isConnected).toBe(true)
  })
  const { result } = renderHook(() => useExportHistory({ mapTitle: 'Course Outline' }))
  expect(result.current.executeJsonExport(undefined, nodes, edges)).toEqual({
    success: true,
    format: 'json',
  })
  const blob = create.mock.calls[0][0]
  const fileContents = await new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result)
    reader.onerror = reject
    reader.readAsText(blob)
  })
  expect(JSON.parse(fileContents)).toMatchObject({ title: 'Course Outline', nodes, edges })
  expect(click).toHaveBeenCalledOnce()
  expect(document.querySelector('a')).toBeNull()
  expect(revoke).toHaveBeenCalledWith('blob:graph')
})

it('surfaces download and snapshot errors and recovers after reopening the dialog', async () => {
  vi.stubGlobal('URL', {
    createObjectURL: () => {
      throw new Error('Download unavailable')
    },
  })
  vi.spyOn(mindMapService, 'getSnapshots').mockRejectedValue(new Error('History unavailable'))
  const { result } = renderHook(() => useExportHistory({ mapId: 'map' }))
  act(() => {
    expect(() => result.current.executeJsonExport()).toThrow('Download unavailable')
  })
  expect(result.current.exportError).toBe('Download unavailable')
  act(() => result.current.openExport())
  expect(result.current.exportError).toBe('')
  act(() => result.current.closeExport())
  expect(result.current.isExportModalOpen).toBe(false)
  await act(async () => {
    expect(await result.current.loadSnapshots()).toEqual([])
  })
  expect(result.current.historyError).toBe('History unavailable')
})
