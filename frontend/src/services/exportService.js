/**
 * Export Service for MindWeave
 * Renders the current mind map canvas to a downloadable PDF or PNG file
 * using the browser DOM (html2canvas) and jsPDF.
 *
 * Two export scopes are supported:
 * - `viewport` — captures exactly what the user sees right now.
 * - `full` — refits the React Flow viewport to include EVERY node, captures,
 *   then restores the user's previous viewport.
 *
 * The functions `resolvePageDimensions`, `computeContainFit`, `sanitizeFileName`
 * and `resolveRenderBackground` are exported pure helpers used by unit tests.
 */

export const PAGE_SIZES = Object.freeze({
  A4: { label: 'A4', width: 595.28, height: 841.89 },
  Letter: { label: 'Letter', width: 612, height: 792 },
})

const DARK_BACKGROUND = '#181D1A'
const LIGHT_BACKGROUND = '#FFFFFF'
export const TRANSPARENT_BACKGROUND = 'transparent'

/**
 * Resolve the page dimensions (in points, 72dpi) for a page size + orientation.
 * Pure helper — unit tested.
 */
export function resolvePageDimensions(pageSize = 'A4', orientation = 'portrait') {
  const base = PAGE_SIZES[pageSize] || PAGE_SIZES.A4
  if (orientation === 'landscape') {
    return { width: base.height, height: base.width }
  }
  return { width: base.width, height: base.height }
}

/**
 * Resolve the background color to paint behind the exported raster.
 * Pure helper — unit tested.
 * Transparent is honored only for PNG; PDF exports always paint a page
 * background so the document remains legible when printed.
 */
export function resolveRenderBackground(background = 'light', format = 'pdf') {
  switch (background) {
    case 'dark':
      return DARK_BACKGROUND
    case 'transparent':
      return format === 'png' ? TRANSPARENT_BACKGROUND : LIGHT_BACKGROUND
    case 'light':
    default:
      return LIGHT_BACKGROUND
  }
}

/**
 * Compute a "contain" fit: scale image inside a box preserving aspect ratio.
 * Returns { width, height, x, y, scale }. Pure helper — unit tested.
 */
export function computeContainFit(imageWidth, imageHeight, boxWidth, boxHeight) {
  if (
    !Number.isFinite(imageWidth) ||
    !Number.isFinite(imageHeight) ||
    imageWidth <= 0 ||
    imageHeight <= 0
  ) {
    return { width: boxWidth, height: boxHeight, x: 0, y: 0, scale: 1 }
  }
  const scale = Math.min(boxWidth / imageWidth, boxHeight / imageHeight)
  const width = Math.floor(imageWidth * scale)
  const height = Math.floor(imageHeight * scale)
  return {
    width,
    height,
    x: Math.floor((boxWidth - width) / 2),
    y: Math.floor((boxHeight - height) / 2),
    scale,
  }
}

/**
 * Slugify a map title into a safe file name component.
 * Pure helper — unit tested.
 */
export function sanitizeFileName(title, fallback = 'mindmap') {
  const cleaned = String(title || '')
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9\s_-]/g, '')
    .replace(/[\s_]+/g, '_')
    .replace(/-+/g, '-')
    .replace(/^[_-]+|[_-]+$/g, '')
  return cleaned || fallback
}

/** Map raw UI scale choice to html2canvas `scale` device multiplier. */
export function resolveScaleMultiplier(scale = '1x') {
  return scale === '2x' ? 2 : 1
}

const STAGE_LABELS = {
  10: 'Preparing export…',
  35: 'Framing full map layout…',
  55: 'Rasterizing canvas…',
  75: 'Composing document…',
  90: 'Saving file…',
  100: 'Export complete',
}

/** Generate the exported file name. */
export function buildExportFileName(title, format = 'png') {
  return `${sanitizeFileName(title)}_mindmap.${format}`
}

/**
 * Export the mind map canvas to a file and trigger a download.
 *
 * @param {object} args
 * @param {string} args.mapTitle      - Title used for the exported file name
 * @param {object} args.options       - { format, pageSize, orientation, scale, background, scope }
 * @param {function} args.onProgress  - Called with 0-100 progress values
 * @param {function} args.onStage     - Optional stage label callback
 * @param {{ fitAllNodes: Function, getViewport: Function }} args.flowApi - React Flow imperative API
 * @returns {Promise<{ fileName: string, format: string }>}
 */
export async function exportMindMap({ mapTitle, options = {}, onProgress, onStage, flowApi }) {
  const format = options.format === 'png' ? 'png' : 'pdf'
  const background = options.background || 'light'
  const scale = options.scale || '1x'
  const pageSize = options.pageSize === 'Letter' ? 'Letter' : 'A4'
  const orientation = options.orientation === 'landscape' ? 'landscape' : 'portrait'
  const scope = options.scope === 'full' ? 'full' : 'viewport'

  const report = (value) => {
    const clamped = Math.max(0, Math.min(100, Math.round(value)))
    const keys = Object.keys(STAGE_LABELS)
      .map(Number)
      .filter((k) => k <= clamped)
    const stageKey = keys.length > 0 ? keys[keys.length - 1] : 10
    const stageLabel = STAGE_LABELS[clamped] || STAGE_LABELS[stageKey]
    if (typeof onProgress === 'function') onProgress(clamped)
    if (typeof onStage === 'function') onStage(stageLabel)
  }

  const container = document.getElementById('mindmap-canvas-export')
  if (!container) {
    throw new Error('Export target not found. Switch to Canvas view and try again.')
  }

  const previousViewport = typeof flowApi?.getViewport === 'function' ? flowApi.getViewport() : null

  try {
    report(10)

    // 1) If full-map export requested, refit the viewport to include all nodes
    if (scope === 'full' && typeof flowApi?.fitAllNodes === 'function') {
      report(35)
      await flowApi.fitAllNodes()
      // Let React Flow + SVG edges settle before cloning the DOM
      await new Promise((resolve) => setTimeout(resolve, 120))
      await waitForAnimationFrames(2)
    }

    // 2) Rasterize the canvas DOM
    report(55)
    const { default: html2canvas } = await import('html2canvas')
    const renderBackground = resolveRenderBackground(background, format)
    const canvas = await html2canvas(container, {
      backgroundColor: renderBackground === TRANSPARENT_BACKGROUND ? null : renderBackground,
      scale: resolveScaleMultiplier(scale),
      useCORS: true,
      logging: false,
      onclone: (clonedDoc, clonedElement) => prepareClonedCanvasForExport(clonedDoc, clonedElement),
      ignoreElements: (element) =>
        element.classList?.contains('react-flow__controls') ||
        element.classList?.contains('react-flow__minimap') ||
        element.classList?.contains('node-inspector-flyout') ||
        element.classList?.contains('canvas-toast-alert'),
    })

    report(75)

    // 3) Compose output document
    const fileName = buildExportFileName(mapTitle, format)

    if (format === 'png') {
      await downloadCanvasAsPng(canvas, fileName)
    } else {
      const { default: jsPDF } = await import('jspdf')
      composePdf(jsPDF, canvas, { pageSize, orientation, background: renderBackground, fileName })
    }

    report(100)
    return { fileName, format }
  } catch (err) {
    const message = err?.message || 'Export failed. Please try again.'
    throw new Error(message, { cause: err })
  } finally {
    // 4) Always restore the user's viewport, even on failure
    if (previousViewport && typeof flowApi?.setViewport === 'function') {
      try {
        await flowApi.setViewport(previousViewport)
      } catch {
        // Restoring the viewport is best-effort; export result still stands
      }
    }
  }
}

function downloadCanvasAsPng(canvas, fileName) {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (!blob) {
        reject(new Error('Failed to encode the PNG image.'))
        return
      }
      triggerBlobDownload(blob, fileName)
      resolve(fileName)
    }, 'image/png')
  })
}

function composePdf(jsPDF, canvas, { pageSize, orientation, background, fileName }) {
  const { width, height } = resolvePageDimensions(pageSize, orientation)
  const margin = 24 // 72dpi / 3 = 24pt
  const box = { width: width - margin * 2, height: height - margin * 2 }
  const fit = computeContainFit(canvas.width, canvas.height, box.width, box.height)

  const orientationName = orientation === 'landscape' ? 'landscape' : 'portrait'
  const doc = new jsPDF({
    orientation: orientationName,
    unit: 'pt',
    format: pageSize === 'Letter' ? 'letter' : 'a4',
    compress: true,
  })

  // Paint page background (opaque for print fidelity)
  const rgb = hexToRgb(background || LIGHT_BACKGROUND)
  doc.setFillColor(rgb.r, rgb.g, rgb.b)
  doc.rect(0, 0, width, height, 'F')

  const dataUrl = canvas.toDataURL('image/png')
  doc.addImage(
    dataUrl,
    'PNG',
    margin + fit.x,
    margin + fit.y,
    fit.width,
    fit.height,
    undefined,
    'FAST',
  )
  doc.save(fileName)
}

function hexToRgb(hex) {
  const value = String(hex || LIGHT_BACKGROUND).replace('#', '')
  const normalized =
    value.length === 3
      ? value
          .split('')
          .map((c) => c + c)
          .join('')
      : value.padEnd(6, 'f')
  const r = parseInt(normalized.slice(0, 2), 16) || 255
  const g = parseInt(normalized.slice(2, 4), 16) || 255
  const b = parseInt(normalized.slice(4, 6), 16) || 255
  return { r, g, b }
}

function triggerBlobDownload(blob, fileName) {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = fileName
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

const EDGE_SVG_PADDING = 24
const SVG_NS = 'http://www.w3.org/2000/svg'
const SVG_SHAPE_PROPS = [
  'fill',
  'fillOpacity',
  'stroke',
  'strokeWidth',
  'strokeOpacity',
  'strokeDasharray',
  'strokeLinecap',
  'strokeLinejoin',
  'opacity',
]
const SVG_TEXT_PROPS = ['fontFamily', 'fontSize', 'fontWeight', 'textAnchor', 'dominantBaseline']

function waitForAnimationFrames(count = 2) {
  if (typeof requestAnimationFrame !== 'function') {
    return Promise.resolve()
  }
  return new Promise((resolve) => {
    let remaining = count
    const step = () => {
      remaining -= 1
      if (remaining <= 0) {
        resolve()
        return
      }
      requestAnimationFrame(step)
    }
    requestAnimationFrame(step)
  })
}

/**
 * Compute bounding box of an SVG path's coordinates when `getBBox()` is unavailable.
 * Handles absolute and relative M/L/Q/C/S/T/H/V/A/Z commands emitted by React Flow.
 */
export function extractPathBounds(d) {
  if (!d || typeof d !== 'string') return null
  const tokens = d.match(/[a-zA-Z]|[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?/g)
  if (!tokens || tokens.length === 0) return null

  let minX = Infinity
  let minY = Infinity
  let maxX = -Infinity
  let maxY = -Infinity
  let curX = 0
  let curY = 0
  let startX = 0
  let startY = 0
  let cmd = ''
  let i = 0

  const record = (x, y) => {
    if (!Number.isFinite(x) || !Number.isFinite(y)) return
    minX = Math.min(minX, x)
    minY = Math.min(minY, y)
    maxX = Math.max(maxX, x)
    maxY = Math.max(maxY, y)
  }

  const nextNum = () => {
    if (i >= tokens.length || /^[a-zA-Z]$/.test(tokens[i])) return null
    const val = Number(tokens[i++])
    return Number.isFinite(val) ? val : null
  }

  while (i < tokens.length) {
    if (/^[a-zA-Z]$/.test(tokens[i])) {
      cmd = tokens[i++]
      if (cmd === 'Z' || cmd === 'z') {
        curX = startX
        curY = startY
        record(curX, curY)
      }
      continue
    }

    const isRel = cmd >= 'a' && cmd <= 'z'
    const upper = cmd.toUpperCase()

    if (upper === 'H') {
      const val = nextNum()
      if (val === null) break
      curX = isRel ? curX + val : val
      record(curX, curY)
    } else if (upper === 'V') {
      const val = nextNum()
      if (val === null) break
      curY = isRel ? curY + val : val
      record(curX, curY)
    } else if (upper === 'A') {
      const rx = nextNum()
      const ry = nextNum()
      const rot = nextNum()
      const largeArc = nextNum()
      const sweep = nextNum()
      const x = nextNum()
      const y = nextNum()
      if ([rx, ry, rot, largeArc, sweep, x, y].some((v) => v === null)) break
      curX = isRel ? curX + x : x
      curY = isRel ? curY + y : y
      record(curX, curY)
    } else if (upper === 'C') {
      const x1 = nextNum()
      const y1 = nextNum()
      const x2 = nextNum()
      const y2 = nextNum()
      const x = nextNum()
      const y = nextNum()
      if ([x1, y1, x2, y2, x, y].some((v) => v === null)) break
      const bx = isRel ? curX : 0
      const by = isRel ? curY : 0
      record(bx + x1, by + y1)
      record(bx + x2, by + y2)
      curX = bx + x
      curY = by + y
      record(curX, curY)
    } else if (upper === 'Q' || upper === 'S') {
      const x1 = nextNum()
      const y1 = nextNum()
      const x = nextNum()
      const y = nextNum()
      if ([x1, y1, x, y].some((v) => v === null)) break
      const bx = isRel ? curX : 0
      const by = isRel ? curY : 0
      record(bx + x1, by + y1)
      curX = bx + x
      curY = by + y
      record(curX, curY)
    } else {
      const x = nextNum()
      const y = nextNum()
      if (x === null || y === null) break
      curX = isRel ? curX + x : x
      curY = isRel ? curY + y : y
      if (upper === 'M') {
        startX = curX
        startY = curY
        // Subsequent coordinate pairs after M are treated as implicit L commands
        cmd = isRel ? 'l' : 'L'
      }
      record(curX, curY)
    }
  }

  if (!Number.isFinite(minX) || !Number.isFinite(minY)) return null
  return { x: minX, y: minY, width: Math.max(0, maxX - minX), height: Math.max(0, maxY - minY) }
}

function extractSvgGeometryBounds(svg) {
  let minX = Infinity
  let minY = Infinity
  let maxX = -Infinity
  let maxY = -Infinity

  const includeRect = (x, y, width, height) => {
    if (![x, y, width, height].every(Number.isFinite)) return
    minX = Math.min(minX, x)
    minY = Math.min(minY, y)
    maxX = Math.max(maxX, x + width)
    maxY = Math.max(maxY, y + height)
  }

  svg.querySelectorAll('path[d]').forEach((pathEl) => {
    const b = extractPathBounds(pathEl.getAttribute('d'))
    if (b) includeRect(b.x, b.y, b.width, b.height)
  })

  svg.querySelectorAll('rect').forEach((rectEl) => {
    const x = Number(rectEl.getAttribute('x') || 0)
    const y = Number(rectEl.getAttribute('y') || 0)
    const w = Number(rectEl.getAttribute('width') || 0)
    const h = Number(rectEl.getAttribute('height') || 0)
    includeRect(x, y, w, h)
  })

  svg.querySelectorAll('text').forEach((textEl) => {
    const x = Number(textEl.getAttribute('x') || 0)
    const y = Number(textEl.getAttribute('y') || 0)
    includeRect(x - 40, y - 12, 80, 24)
  })

  if (!Number.isFinite(minX) || !Number.isFinite(minY)) return null
  return { x: minX, y: minY, width: Math.max(0, maxX - minX), height: Math.max(0, maxY - minY) }
}

function computeSvgContentBounds(svg) {
  if (typeof svg.getBBox === 'function') {
    try {
      const box = svg.getBBox()
      if (
        box &&
        Number.isFinite(box.x) &&
        Number.isFinite(box.y) &&
        Number.isFinite(box.width) &&
        Number.isFinite(box.height) &&
        (box.width > 0 || box.height > 0)
      ) {
        return { x: box.x, y: box.y, width: box.width, height: box.height }
      }
    } catch {
      // Fall through to attribute-based geometry fallback
    }
  }
  return extractSvgGeometryBounds(svg)
}

function inlineSvgStyles(svg, win) {
  svg.querySelectorAll('.react-flow__edge-interaction').forEach((el) => el.remove())

  const targets = svg.querySelectorAll(
    'path, rect, circle, ellipse, line, polyline, polygon, text, tspan',
  )
  targets.forEach((el) => {
    const tag = el.tagName.toLowerCase()
    const isText = tag === 'text' || tag === 'tspan'
    const isEdgePath = el.classList?.contains('react-flow__edge-path')
    const explicitFill = el.style.fill || el.getAttribute('fill') || ''
    const hasCustomFill =
      explicitFill !== '' &&
      explicitFill !== 'none' &&
      explicitFill !== 'transparent' &&
      explicitFill !== 'rgba(0, 0, 0, 0)'

    if (win && typeof win.getComputedStyle === 'function') {
      const computed = win.getComputedStyle(el)
      const props = isText ? [...SVG_SHAPE_PROPS, ...SVG_TEXT_PROPS] : SVG_SHAPE_PROPS
      props.forEach((prop) => {
        if (isEdgePath && prop === 'fill' && !hasCustomFill) return
        const val = computed[prop]
        if (val !== undefined && val !== '') {
          el.style[prop] = val
        }
      })
    }

    if (isEdgePath && !hasCustomFill) {
      el.style.fill = 'none'
    }
  })
}

/**
 * Prepare cloned React Flow SVG edges before html2canvas serializes them.
 *
 * `@xyflow/react` v12 renders each edge inside its own `position: absolute` `<svg>`
 * with `overflow: visible` and no explicit `width`/`height`/`viewBox`. When html2canvas
 * serializes an `<svg>` via `XMLSerializer` into an `<img>`, `overflow: visible` is ignored
 * and CSS rules from external stylesheets are stripped. Giving each edge `<svg>` explicit
 * flow-space `left`/`top`/`width`/`height`/`viewBox` plus inlined styles makes edges
 * rasterize identically in both PNG and PDF exports.
 */
export function prepareClonedCanvasForExport(clonedDoc, clonedRoot) {
  const root = clonedRoot || clonedDoc?.getElementById('mindmap-canvas-export')
  if (!root) return

  const win = clonedDoc?.defaultView || (typeof window !== 'undefined' ? window : null)
  const sharedDefs = Array.from(root.querySelectorAll('.react-flow__marker defs'))

  root.querySelectorAll('.react-flow__edges').forEach((edgesLayer) => {
    edgesLayer.style.position = 'absolute'
    edgesLayer.style.left = '0px'
    edgesLayer.style.top = '0px'
    edgesLayer.style.overflow = 'visible'

    edgesLayer.querySelectorAll('svg').forEach((svg) => {
      if (svg.classList?.contains('react-flow__marker')) return

      inlineSvgStyles(svg, win)

      if (
        sharedDefs.length > 0 &&
        !svg.querySelector('defs') &&
        svg.querySelector('[marker-end], [marker-start], [marker-mid]')
      ) {
        const defsHolder = clonedDoc.createElementNS(SVG_NS, 'defs')
        sharedDefs.forEach((defsEl) => {
          Array.from(defsEl.children).forEach((child) => {
            defsHolder.appendChild(child.cloneNode(true))
          })
        })
        if (defsHolder.children.length > 0) {
          svg.insertBefore(defsHolder, svg.firstChild)
        }
      }

      const bounds = computeSvgContentBounds(svg)
      if (!bounds) return

      const vx = bounds.x - EDGE_SVG_PADDING
      const vy = bounds.y - EDGE_SVG_PADDING
      const vw = Math.max(1, bounds.width) + EDGE_SVG_PADDING * 2
      const vh = Math.max(1, bounds.height) + EDGE_SVG_PADDING * 2

      svg.style.position = 'absolute'
      svg.style.left = `${vx}px`
      svg.style.top = `${vy}px`
      svg.style.width = `${vw}px`
      svg.style.height = `${vh}px`
      svg.style.overflow = 'visible'
      svg.setAttribute('width', String(vw))
      svg.setAttribute('height', String(vh))
      svg.setAttribute('viewBox', `${vx} ${vy} ${vw} ${vh}`)
      svg.setAttribute('preserveAspectRatio', 'none')
      if (!svg.getAttribute('xmlns')) {
        svg.setAttribute('xmlns', SVG_NS)
      }
    })
  })
}
