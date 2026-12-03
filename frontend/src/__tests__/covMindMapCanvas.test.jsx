// @vitest-environment jsdom
import React from 'react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent, cleanup } from '@testing-library/react'

vi.mock('@xyflow/react', async () => {
  const actual = await vi.importActual('@xyflow/react')
  return {
    ...actual,
    ReactFlow: function MockReactFlow(props) {
      return (
        <div data-testid="rf-harness">
          <button
            type="button"
            onClick={() =>
              props.onNodeClick?.(
                {},
                {
                  id: 'n1',
                  position: { x: 10, y: 20 },
                  data: { label: 'Node 1', nodeType: 'concept' },
                },
              )
            }
          >
            TriggerNodeClick
          </button>
          <button type="button" onClick={() => props.onPaneClick?.()}>
            TriggerPaneClick
          </button>
          <button
            type="button"
            onClick={() =>
              props.onNodeDragStop?.({}, { id: 'n1', position: { x: 123.4, y: 456.6 } })
            }
          >
            TriggerDragStop
          </button>
          <button
            type="button"
            onClick={() => {
              props.isValidConnection?.({ source: 'n1', target: 'n2' })
              props.isValidConnection?.({ source: 'n1', target: 'r1' })
            }}
          >
            TriggerIsValid
          </button>
          <button
            type="button"
            onClick={() => {
              props.onConnect?.({ source: 'r1', target: 'n2' })
              props.onConnect?.({ source: 'n1', target: 'r1' })
            }}
          >
            TriggerConnect
          </button>
          <button
            type="button"
            onClick={() => {
              props.onReconnect?.({ id: 'e1' }, { source: 'r1', target: 'n2' })
              props.onReconnect?.({ id: 'e1' }, { source: 'n1', target: 'r1' })
            }}
          >
            TriggerReconnect
          </button>
          <button type="button" onClick={() => props.onConnectEnd?.()}>
            TriggerConnectEnd
          </button>
          <button type="button" onClick={() => props.onNodeDoubleClick?.({}, { id: 'n1' })}>
            TriggerDoubleClick
          </button>
          {props.children}
        </div>
      )
    },
    Background: () => null,
    Controls: () => null,
    MiniMap: () => null,
    useReactFlow: () => ({
      getNodes: () => [
        { id: 'r1', position: { x: 0, y: 0 }, measured: { width: 100, height: 50 } },
      ],
      fitBounds: vi.fn(),
      getViewport: () => ({ x: 0, y: 0, zoom: 1 }),
      setViewport: vi.fn(),
      fitView: vi.fn(),
    }),
  }
})

import { MindMapCanvas } from '../components/canvas/MindMapCanvas'

describe('Coverage: MindMapCanvas interactive ReactFlow handlers', () => {
  afterEach(() => cleanup())

  it('exercises node click, pane click, drag stop, connection validation, connect, reconnect, connectEnd, doubleClick, and setCenter fallback', () => {
    const callbacks = {
      onNodeSelect: vi.fn(),
      onPaneClick: vi.fn(),
      onNodePositionChange: vi.fn(),
      onConnect: vi.fn(),
      onReconnect: vi.fn(),
      onToast: vi.fn(),
      onStartEditing: vi.fn(),
    }
    const flowApiRef = { current: null }

    render(
      <MindMapCanvas
        rawNodes={[
          { id: 'r1', label: 'Root', node_type: 'root', pos_x: 0, pos_y: 0 },
          { id: 'n1', label: 'N1', node_type: 'concept', pos_x: 100, pos_y: 100 },
          { id: 'n2', label: 'N2', node_type: 'concept', pos_x: 200, pos_y: 200 },
        ]}
        rawEdges={[{ id: 'e1', source_node_id: 'r1', target_node_id: 'n1' }]}
        flowApiRef={flowApiRef}
        {...callbacks}
      />,
    )

    fireEvent.click(screen.getByText('TriggerNodeClick'))
    expect(callbacks.onNodeSelect).toHaveBeenCalledWith(expect.objectContaining({ id: 'n1' }))

    fireEvent.click(screen.getByText('TriggerPaneClick'))
    expect(callbacks.onPaneClick).toHaveBeenCalled()

    fireEvent.click(screen.getByText('TriggerDragStop'))
    expect(callbacks.onNodePositionChange).toHaveBeenCalledWith('n1', 123, 457)

    fireEvent.click(screen.getByText('TriggerIsValid'))
    fireEvent.click(screen.getByText('TriggerConnectEnd'))
    expect(callbacks.onToast).toHaveBeenCalled()

    fireEvent.click(screen.getByText('TriggerConnect'))
    expect(callbacks.onConnect).toHaveBeenCalledWith({ source: 'r1', target: 'n2' })

    fireEvent.click(screen.getByText('TriggerReconnect'))
    expect(callbacks.onReconnect).toHaveBeenCalled()

    fireEvent.click(screen.getByText('TriggerDoubleClick'))
    expect(callbacks.onStartEditing).toHaveBeenCalledWith('n1')

    // Exercise setCenter fallback (when rf.setCenter is absent)
    flowApiRef.current.setCenter(50, 60, { zoom: 1.5 })
    flowApiRef.current.fitAllNodes()
  })
})
