import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { CanvasDock } from '../components/canvas/CanvasDock'
import { MapSourcesSidebar } from '../components/canvas/MapSourcesSidebar'
import { ResearchDegradedBanner } from '../components/canvas/ResearchDegradedBanner'
import { SaveStatusBadge } from '../components/canvas/SaveStatusBadge'
import { SAVE_STATUS } from '../components/canvas/useSaveStatus'
import { Button } from '../components/common/Button'
import { DashboardSearchSkeleton } from '../components/dashboard/DashboardSearchSkeleton'
import { MindMapCard } from '../components/dashboard/MindMapCard'
import { ArchivalStepper } from '../components/generator/ArchivalStepper'

describe('dashboard result states', () => {
  it('announces loading and keeps all six placeholder cards hidden from accessibility tools', () => {
    const html = renderToStaticMarkup(
      <DashboardSearchSkeleton showingSkeleton searchQuery="map" maps={[]} />,
    )
    expect(html).toContain('aria-busy="true"')
    expect(html.match(/class="skeleton-card" aria-hidden="true"/g)).toHaveLength(6)
    expect(html).not.toContain('No matching mind maps')
  })

  it('distinguishes between no search matches and an empty workspace', () => {
    const filtered = renderToStaticMarkup(
      <DashboardSearchSkeleton searchQuery="biology" maps={[]} />,
    )
    expect(filtered).toContain('No matching mind maps')
    expect(filtered).toContain('biology')
    expect(filtered).toContain('Clear search filter')
    const empty = renderToStaticMarkup(<DashboardSearchSkeleton searchQuery="" maps={[]} />)
    expect(empty).toContain('No mind maps found')
    expect(empty).toContain('Create your first mind map')
    expect(
      renderToStaticMarkup(<DashboardSearchSkeleton searchQuery="" maps={[{ id: 'found' }]} />),
    ).toBe('')
  })

  it('shows live progress for a pending map and a preview for a finished one', () => {
    const generating = renderToStaticMarkup(
      <MindMapCard map={{ id: 'g', title: 'Graph', latest_job_status: 'pending' }} />,
    )
    expect(generating).toContain('Synthesizing... 20%')
    expect(generating).toContain('Background Worker Active')
    expect(generating).not.toContain('card-thumbnail-svg')
    const finished = renderToStaticMarkup(
      <MindMapCard
        map={{
          id: 'm',
          title: 'Knowledge Graph',
          bookmarked: true,
          is_public: true,
          node_count: 1,
          previewData: { core: 'Graph', branches: [{ label: 'Trees', x: 5, y: 8, side: 'left' }] },
        }}
        onDelete={vi.fn()}
      />,
    )
    expect(finished).toContain('card-thumbnail-svg')
    expect(finished).toContain('Trees')
    expect(finished).toContain('1 concept')
    expect(finished).toContain('Public')
    expect(finished).toContain('aria-label="Remove from archive"')
    expect(finished).toContain('aria-label="Delete mind map"')
  })
})

describe('editor announcements and controls', () => {
  it.each([
    [SAVE_STATUS.SAVING, 'Saving...', 'status'],
    [SAVE_STATUS.SAVED, 'Saved', 'status'],
    [SAVE_STATUS.ERROR, 'Save failed. Retry saving.', 'button'],
  ])('announces the appropriate save state for %s', (status, label, role) => {
    const html = renderToStaticMarkup(<SaveStatusBadge status={status} />)
    expect(html).toContain('role="' + role + '"')
    expect(html).toContain('aria-label="' + label + '"')
  })

  it('makes keyboard retry available for failed saves only', () => {
    const retry = vi.fn()
    const errorBadge = SaveStatusBadge({ status: SAVE_STATUS.ERROR, onRetry: retry })
    const avoidScroll = vi.fn()
    errorBadge.props.onKeyDown({ key: 'ArrowDown', preventDefault: avoidScroll })
    expect(retry).not.toHaveBeenCalled()
    errorBadge.props.onKeyDown({ key: ' ', preventDefault: avoidScroll })
    errorBadge.props.onClick()
    expect(avoidScroll).toHaveBeenCalledOnce()
    expect(retry).toHaveBeenCalledTimes(2)
    const savedBadge = SaveStatusBadge({ status: SAVE_STATUS.SAVED, onRetry: retry })
    savedBadge.props.onClick()
    expect(retry).toHaveBeenCalledTimes(2)
  })

  it('shows current zoom and gives each canvas action a readable name', () => {
    const html = renderToStaticMarkup(<CanvasDock zoom={125} />)
    for (const label of ['Zoom out', 'Zoom in', 'Fit to screen']) {
      expect(html).toContain('aria-label="' + label + '"')
    }
    expect(html).toContain('125%')
    expect(html).toContain('Auto-Layout')
  })

  it.each([
    ['primary', 'btn-primary'],
    ['secondary', 'btn-secondary'],
    ['ghost', 'btn-ghost'],
  ])('composes %s button styles without dropping native attributes', (variant, theme) => {
    const html = renderToStaticMarkup(
      <Button type="submit" disabled variant={variant} className="custom">
        Send
      </Button>,
    )
    expect(html).toContain('class="btn ' + theme + ' custom"')
    expect(html).toContain('type="submit"')
    expect(html).toContain('disabled=""')
    expect(html).toContain('>Send</button>')
  })
})

describe('research notices and synthesis stages', () => {
  it('renders no notice until degraded research is reported', () => {
    expect(renderToStaticMarkup(<ResearchDegradedBanner />)).toBe('')
  })

  it('announces the supplied reason and makes an inline notice dismissible', () => {
    const html = renderToStaticMarkup(
      <ResearchDegradedBanner inline reason="Search reached its time limit" onDismiss={vi.fn()} />,
    )
    expect(html).toContain('role="alert"')
    expect(html).toContain('research-degraded-banner inline')
    expect(html).toContain('Search reached its time limit')
    expect(html).toContain('aria-label="Dismiss research notice"')
    expect(renderToStaticMarkup(<ResearchDegradedBanner reason />)).toContain(
      'temporarily unavailable',
    )
  })

  it('shows a live stage and transitions to completed progress', () => {
    const active = renderToStaticMarkup(<ArchivalStepper currentStep={3} progressPercent={66} />)
    expect(active).toContain('Structuring graph hierarchy')
    expect(active).toContain('Processing')
    expect(active).toContain('width:66%')
    const done = renderToStaticMarkup(<ArchivalStepper currentStep={4} progressPercent={102} />)
    expect(done).toContain('width:100%')
    expect(done.match(/class="step-indicator-check"/g)).toHaveLength(4)
    expect(done).not.toContain('Processing')
  })

  it('shows grouped sources, attribution, and linked concepts', () => {
    const wiki = 'https://en.wikipedia.org/wiki/Graph'
    const nodes = [
      { id: '1', label: 'Paths', source_url: wiki, source_label: 'Graph' },
      { id: '2', label: 'Trees', source_url: wiki },
      { id: '3', label: 'Seed', source_type: 'seed', source_label: 'Lecture' },
    ]
    expect(renderToStaticMarkup(<MapSourcesSidebar isOpen={false} nodes={nodes} />)).toBe('')
    expect(renderToStaticMarkup(<MapSourcesSidebar isOpen />)).toContain(
      'No specific research sources',
    )
    const html = renderToStaticMarkup(<MapSourcesSidebar isOpen nodes={nodes} />)
    expect(html).toContain('2 external groundings')
    expect(html).toContain('CC BY-SA 4.0')
    expect(html).toContain('href="' + wiki + '"')
    expect(html).toMatch(/Cited in 2 concepts/)
    expect(html).toContain('>Paths</button>')
    expect(html).toContain('>Trees</button>')
    expect(html).toContain('Lecture')
  })
})
