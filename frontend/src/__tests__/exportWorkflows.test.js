import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { exportMindMap, extractPathBounds } from '../services/exportService'

const { rasterize, createPdf, pdf } = vi.hoisted(() => {
  const pdf = { setFillColor: vi.fn(), rect: vi.fn(), addImage: vi.fn(), save: vi.fn() }
  return {
    rasterize: vi.fn(),
    createPdf: vi.fn(function () {
      return pdf
    }),
    pdf,
  }
})

vi.mock('html2canvas', () => ({ default: rasterize }))
vi.mock('jspdf', () => ({ default: createPdf }))

beforeEach(() => vi.clearAllMocks())
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

function canvasTarget() {
  const anchor = { click: vi.fn() }
  const canvas = { tagName: 'DIV' }
  const doc = {
    body: { appendChild: vi.fn(), removeChild: vi.fn() },
    createElement: vi.fn(() => anchor),
    getElementById: vi.fn(() => canvas),
  }
  vi.stubGlobal('document', doc)
  return { anchor, canvas, doc }
}

describe('map export workflow', () => {
  it('rejects export outside the canvas view before trying to render', async () => {
    vi.stubGlobal('document', { getElementById: vi.fn(() => null) })
    await expect(exportMindMap({ mapTitle: 'My map' })).rejects.toThrow('Switch to Canvas view')
    expect(rasterize).not.toHaveBeenCalled()
  })

  it('fits the rasterized content on a landscape Letter PDF and reports progress', async () => {
    const { canvas, doc } = canvasTarget()
    const dataUrl = 'data:image/png;base64,test'
    rasterize.mockResolvedValueOnce({ width: 400, height: 200, toDataURL: () => dataUrl })
    const progress = vi.fn()
    const stage = vi.fn()

    const result = await exportMindMap({
      mapTitle: 'Trees and Graphs',
      options: { format: 'pdf', pageSize: 'Letter', orientation: 'landscape', background: 'dark' },
      onProgress: progress,
      onStage: stage,
    })

    expect(result).toEqual({ fileName: 'trees_and_graphs_mindmap.pdf', format: 'pdf' })
    expect(doc.getElementById).toHaveBeenCalledWith('mindmap-canvas-export')
    expect(rasterize).toHaveBeenCalledWith(
      canvas,
      expect.objectContaining({ backgroundColor: '#181D1A', scale: 1, useCORS: true }),
    )
    const config = rasterize.mock.calls[0][1]
    expect(
      config.ignoreElements({ classList: { contains: (name) => name === 'react-flow__minimap' } }),
    ).toBe(true)
    expect(config.ignoreElements({ classList: { contains: () => false } })).toBe(false)
    expect(createPdf).toHaveBeenCalledWith({
      orientation: 'landscape',
      unit: 'pt',
      format: 'letter',
      compress: true,
    })
    expect(pdf.setFillColor).toHaveBeenCalledWith(24, 29, 26)
    expect(pdf.rect).toHaveBeenCalledWith(0, 0, 792, 612, 'F')
    expect(pdf.addImage).toHaveBeenCalledWith(dataUrl, 'PNG', 24, 120, 744, 372, undefined, 'FAST')
    expect(pdf.save).toHaveBeenCalledWith(result.fileName)
    expect(progress.mock.calls.flat()).toEqual([10, 55, 75, 100])
    expect(stage).toHaveBeenCalledTimes(4)
  })

  it('exports transparent PNG, downloads the blob and releases its object URL', async () => {
    const { anchor, doc } = canvasTarget()
    const blob = new Blob(['png'], { type: 'image/png' })
    const toBlob = vi.fn((callback) => callback(blob))
    const create = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:test-image')
    const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    rasterize.mockResolvedValueOnce({ toBlob })

    const result = await exportMindMap({
      mapTitle: 'Trees',
      options: { format: 'png', background: 'transparent', scale: '2x' },
    })

    expect(result).toEqual({ fileName: 'trees_mindmap.png', format: 'png' })
    expect(toBlob).toHaveBeenCalledWith(expect.any(Function), 'image/png')
    expect(rasterize.mock.calls[0][1]).toMatchObject({ backgroundColor: null, scale: 2 })
    expect(create).toHaveBeenCalledWith(blob)
    expect(anchor).toMatchObject({ href: 'blob:test-image', download: result.fileName })
    expect(doc.body.appendChild).toHaveBeenCalledWith(anchor)
    expect(anchor.click).toHaveBeenCalledOnce()
    expect(doc.body.removeChild).toHaveBeenCalledWith(anchor)
    expect(revoke).toHaveBeenCalledWith('blob:test-image')
  })

  it('restores the prior viewport even when full-map PNG encoding fails', async () => {
    vi.useFakeTimers()
    const { canvas } = canvasTarget()
    const viewport = { x: 40, y: 60, zoom: 1.25 }
    const calls = []
    const flow = {
      getViewport: vi.fn(() => viewport),
      fitAllNodes: vi.fn(() => calls.push('fit')),
      setViewport: vi.fn(() => {
        calls.push('restore')
      }),
    }
    vi.stubGlobal('requestAnimationFrame', (frame) => setTimeout(frame, 1))
    rasterize.mockImplementationOnce(async () => {
      calls.push('render')
      return { toBlob: (callback) => callback(null) }
    })
    const exporting = exportMindMap({
      mapTitle: 'Trees',
      flowApi: flow,
      options: { format: 'png', scope: 'full' },
    })
    const rejected = expect(exporting).rejects.toThrow('Failed to encode')
    await vi.runAllTimersAsync()
    await rejected

    expect(calls).toEqual(['fit', 'render', 'restore'])
    expect(rasterize).toHaveBeenCalledWith(canvas, expect.any(Object))
    expect(flow.setViewport).toHaveBeenCalledWith(viewport)
  })
})

describe('SVG fallback geometry', () => {
  it.each([
    ['M 10 20 h 5 v -8 H 3 V 30 z', { x: 3, y: 12, width: 12, height: 18 }],
    ['m 10 10 c 2 -3 9 10 15 4 s 3 1 20 3', { x: 10, y: 7, width: 35, height: 13 }],
    ['M 1 2 A 5 5 0 0 0 8 9 a 5 5 0 0 0 4 -6', { x: 1, y: 2, width: 11, height: 7 }],
    ['M 1 2 7 8 L 9', { x: 1, y: 2, width: 6, height: 6 }],
    [undefined, null],
    ['   ', null],
    ['L', null],
  ])('computes bounds for %s without a native SVG bounding box', (path, bounds) => {
    expect(extractPathBounds(path)).toEqual(bounds)
  })
})
