// @vitest-environment jsdom
/**
 * Tests for exportService.js — pure helper functions for the map export dialog.
 *
 * Covers:
 *   - File name slugification (sanitizeFileName) and buildExportFileName
 *   - Page dimension resolution + landscape/portrait transform
 *   - Contain-fit image composition math for jsPDF page layout
 *   - Background resolution rules (transparent PNG vs PDF page background)
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import {
  resolvePageDimensions,
  computeContainFit,
  sanitizeFileName,
  resolveRenderBackground,
  resolveScaleMultiplier,
  buildExportFileName,
  extractPathBounds,
  prepareClonedCanvasForExport,
} from '../services/exportService'

describe('resolvePageDimensions', () => {
  it('returns A4 portrait dimensions by default', () => {
    const { width, height } = resolvePageDimensions('A4', 'portrait')
    expect(width).toBeCloseTo(595.28, 1)
    expect(height).toBeCloseTo(841.89, 1)
  })

  it('returns A4 landscape dimensions when orientation flips', () => {
    const { width, height } = resolvePageDimensions('A4', 'landscape')
    expect(width).toBeCloseTo(841.89, 1)
    expect(height).toBeCloseTo(595.28, 1)
  })

  it('returns Letter landscape dimensions', () => {
    const { width, height } = resolvePageDimensions('Letter', 'landscape')
    expect(width).toBe(792)
    expect(height).toBe(612)
  })

  it('falls back to A4 for unknown page size', () => {
    const { width, height } = resolvePageDimensions('B5', 'portrait')
    expect(width).toBeCloseTo(595.28, 1)
    expect(height).toBeCloseTo(841.89, 1)
  })
})

describe('computeContainFit', () => {
  it('maps wide image into box preserving aspect ratio (contain)', () => {
    const fit = computeContainFit(2000, 1000, 547, 588)
    expect(fit.scale).toBeCloseTo(0.2735, 3)
    expect(fit.width).toBe(547)
    expect(fit.height).toBeLessThanOrEqual(588)
    expect(fit.x).toBe(0)
    expect(fit.y).toBeCloseTo(Math.floor((588 - fit.height) / 2), 0)
  })

  it('maps tall image into box preserving aspect ratio (contain)', () => {
    const fit = computeContainFit(1000, 2000, 500, 500)
    expect(fit.scale).toBe(0.25)
    expect(fit.height).toBe(500)
    expect(fit.width).toBe(250)
    expect(fit.y).toBe(0)
    expect(fit.x).toBeCloseTo(Math.floor((500 - fit.width) / 2), 0)
  })

  it('returns box full-size when image dims are invalid', () => {
    expect(computeContainFit(0, 0, 300, 200)).toEqual({
      width: 300,
      height: 200,
      x: 0,
      y: 0,
      scale: 1,
    })
  })
})

describe('sanitizeFileName', () => {
  it('slugifies special characters and spaces into safe name', () => {
    expect(sanitizeFileName('My Mind Map! 2026')).toBe('my_mind_map_2026')
  })

  it('keeps hyphens and underscores intact', () => {
    expect(sanitizeFileName('Quarterly_Plan-v2')).toBe('quarterly_plan-v2')
  })

  it('falls back when the title is empty or all-stripped', () => {
    expect(sanitizeFileName('', 'report')).toBe('report')
    expect(sanitizeFileName('!!!', 'report')).toBe('report')
  })
})

describe('buildExportFileName', () => {
  it('uses the slugged title and the requested format extension', () => {
    expect(buildExportFileName('My Map', 'pdf')).toBe('my_map_mindmap.pdf')
    expect(buildExportFileName('My Map', 'png')).toBe('my_map_mindmap.png')
  })
})

describe('resolveRenderBackground', () => {
  it('honors transparent background only for PNG', () => {
    expect(resolveRenderBackground('transparent', 'png')).toBe('transparent')
    expect(resolveRenderBackground('transparent', 'pdf')).toBe('#FFFFFF')
  })

  it('maps dark and light backgrounds to their hex values', () => {
    expect(resolveRenderBackground('dark', 'pdf')).toBe('#181D1A')
    expect(resolveRenderBackground('dark', 'png')).toBe('#181D1A')
    expect(resolveRenderBackground('light', 'pdf')).toBe('#FFFFFF')
  })
})

describe('resolveScaleMultiplier', () => {
  it('maps 1x and 2x choices to device pixel ratios', () => {
    expect(resolveScaleMultiplier('2x')).toBe(2)
    expect(resolveScaleMultiplier('1x')).toBe(1)
    expect(resolveScaleMultiplier('bogus')).toBe(1)
  })
})

describe('useExportHistory reducer and exports', () => {
  it('exports valid hook and initial state', async () => {
    const mod = await import('../components/canvas/useExportHistory')
    expect(typeof mod.useExportHistory).toBe('function')
    expect(typeof mod.exportHistoryReducer).toBe('function')
    expect(mod.INITIAL_EXPORT_HISTORY_STATE).toBeDefined()
    expect(mod.INITIAL_EXPORT_HISTORY_STATE.isRestoring).toBeUndefined()
  })

  it('exportHistoryReducer handles modal open/close actions correctly', async () => {
    const { exportHistoryReducer, INITIAL_EXPORT_HISTORY_STATE } =
      await import('../components/canvas/useExportHistory')
    const openState = exportHistoryReducer(INITIAL_EXPORT_HISTORY_STATE, { type: 'OPEN_EXPORT' })
    expect(openState.isExportModalOpen).toBe(true)

    const closeState = exportHistoryReducer(openState, { type: 'CLOSE_EXPORT' })
    expect(closeState.isExportModalOpen).toBe(false)
  })
})

describe('extractPathBounds', () => {
  it('computes bounds for smoothstep paths spanning negative and large coordinates', () => {
    const bounds = extractPathBounds('M -120 40 L -120 120 Q -120 130 -110 130 L 420 260')
    expect(bounds).toEqual({
      x: -120,
      y: 40,
      width: 540,
      height: 220,
    })
  })

  it('returns zero-width bounds for straight vertical paths without failing', () => {
    const bounds = extractPathBounds('M 150 50 L 150 250')
    expect(bounds).toEqual({
      x: 150,
      y: 50,
      width: 0,
      height: 200,
    })
  })

  it('returns null for empty or invalid paths', () => {
    expect(extractPathBounds('')).toBeNull()
    expect(extractPathBounds(null)).toBeNull()
  })
})

describe('prepareClonedCanvasForExport', () => {
  const SVG_NS = 'http://www.w3.org/2000/svg'

  function buildClonedCanvasFixture() {
    const root = document.createElement('div')
    root.id = 'mindmap-canvas-export'

    const edgesLayer = document.createElement('div')
    edgesLayer.className = 'react-flow__edges'

    const markerSvg = document.createElementNS(SVG_NS, 'svg')
    markerSvg.setAttribute('class', 'react-flow__marker')
    const defs = document.createElementNS(SVG_NS, 'defs')
    const marker = document.createElementNS(SVG_NS, 'marker')
    marker.setAttribute('id', 'arrow')
    defs.appendChild(marker)
    markerSvg.appendChild(defs)
    edgesLayer.appendChild(markerSvg)

    const edgeSvg = document.createElementNS(SVG_NS, 'svg')
    edgeSvg.style.zIndex = '0'

    const group = document.createElementNS(SVG_NS, 'g')
    group.setAttribute('class', 'react-flow__edge')

    const path = document.createElementNS(SVG_NS, 'path')
    path.setAttribute('class', 'react-flow__edge-path')
    path.setAttribute('d', 'M -100 80 L 320 340')
    path.setAttribute('marker-end', "url('#arrow')")
    path.style.stroke = '#155E63'
    path.style.strokeWidth = '2'

    const interactionPath = document.createElementNS(SVG_NS, 'path')
    interactionPath.setAttribute('class', 'react-flow__edge-interaction')
    interactionPath.setAttribute('d', 'M -100 80 L 320 340')

    group.appendChild(path)
    group.appendChild(interactionPath)
    edgeSvg.appendChild(group)
    edgesLayer.appendChild(edgeSvg)

    const verticalEdgeSvg = document.createElementNS(SVG_NS, 'svg')
    verticalEdgeSvg.style.zIndex = '0'
    const vPath = document.createElementNS(SVG_NS, 'path')
    vPath.setAttribute('class', 'react-flow__edge-path')
    vPath.setAttribute('d', 'M 200 100 L 200 280')
    verticalEdgeSvg.appendChild(vPath)
    edgesLayer.appendChild(verticalEdgeSvg)

    root.appendChild(edgesLayer)
    document.body.appendChild(root)
    return { root, edgesLayer, markerSvg, edgeSvg, verticalEdgeSvg, path, vPath }
  }

  afterEach(() => {
    document.body.innerHTML = ''
  })

  it('assigns explicit bounds, viewBox, and inline styles to React Flow edge SVGs', () => {
    const { root, edgesLayer, markerSvg, edgeSvg, verticalEdgeSvg, path, vPath } =
      buildClonedCanvasFixture()

    prepareClonedCanvasForExport(document, root)

    expect(edgesLayer.style.left).toBe('0px')
    expect(edgesLayer.style.top).toBe('0px')

    // Marker definition SVG is untouched
    expect(markerSvg.getAttribute('viewBox')).toBeNull()

    // Main edge SVG spans (-100..320, 80..340) plus 24px padding on all sides
    expect(edgeSvg.getAttribute('viewBox')).toBe('-124 56 468 308')
    expect(edgeSvg.getAttribute('width')).toBe('468')
    expect(edgeSvg.getAttribute('height')).toBe('308')
    expect(edgeSvg.style.left).toBe('-124px')
    expect(edgeSvg.style.top).toBe('56px')
    expect(edgeSvg.style.width).toBe('468px')
    expect(edgeSvg.style.height).toBe('308px')

    // Transparent interaction hitbox is stripped; edge path preserves transparent fill
    expect(edgeSvg.querySelector('.react-flow__edge-interaction')).toBeNull()
    expect(path.style.fill).toBe('none')
    expect(edgeSvg.querySelector('defs marker#arrow')).not.toBeNull()

    // Straight vertical edge gets non-zero width via padding so html2canvas draws it
    expect(verticalEdgeSvg.getAttribute('viewBox')).toBe('176 76 49 228')
    expect(Number(verticalEdgeSvg.getAttribute('width'))).toBeGreaterThan(0)
    expect(Number(verticalEdgeSvg.getAttribute('height'))).toBeGreaterThan(0)
    expect(vPath.style.fill).toBe('none')
  })
})

describe('exportMindMap html2canvas integration', () => {
  const html2canvasMock = vi.fn()

  beforeEach(() => {
    vi.resetModules()
    const el = document.createElement('div')
    el.id = 'mindmap-canvas-export'
    document.body.appendChild(el)
    globalThis.URL.createObjectURL = vi.fn(() => 'blob:mock')
    globalThis.URL.revokeObjectURL = vi.fn()
  })

  afterEach(() => {
    document.body.innerHTML = ''
    vi.restoreAllMocks()
    vi.doUnmock('html2canvas')
  })

  it('configures html2canvas with an onclone hook that prepares cloned edge SVGs', async () => {
    const mockCanvas = {
      width: 800,
      height: 600,
      toBlob: (cb) => cb(new Blob(['png'], { type: 'image/png' })),
      toDataURL: () => 'data:image/png;base64,abc',
    }
    html2canvasMock.mockResolvedValue(mockCanvas)
    vi.doMock('html2canvas', () => ({ default: html2canvasMock }))

    const { exportMindMap: runExport } = await import('../services/exportService')
    await runExport({
      mapTitle: 'Test Graph',
      options: { format: 'png', scope: 'viewport' },
    })

    expect(html2canvasMock).toHaveBeenCalledTimes(1)
    const callOptions = html2canvasMock.mock.calls[0][1]
    expect(typeof callOptions.onclone).toBe('function')
  })
})
