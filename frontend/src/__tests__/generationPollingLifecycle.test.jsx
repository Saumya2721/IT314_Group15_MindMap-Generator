// @vitest-environment jsdom
import React from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import GenerationProgressView from '../components/generator/GenerationProgressView'
import { mindMapService } from '../services/mindMapService'

function Location() {
  return <output>{useLocation().pathname}</output>
}

function view(props) {
  return render(
    <MemoryRouter>
      <GenerationProgressView fullPage={false} mapId="map" {...props} />
      <Location />
    </MemoryRouter>,
  )
}

const tick = (ms) => act(async () => vi.advanceTimersByTimeAsync(ms))

beforeEach(() => vi.useFakeTimers())
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

it('stops polling after six consecutive connection failures', async () => {
  vi.spyOn(console, 'warn').mockImplementation(() => {})
  const poll = vi.spyOn(mindMapService, 'pollJobStatus').mockRejectedValue(new Error('offline'))
  const onError = vi.fn()
  view({ jobId: 'job', onError })
  await tick(25000)
  expect(onError).toHaveBeenCalledWith(expect.stringContaining('Lost connection'))
  expect(poll).toHaveBeenCalledTimes(6)
  fireEvent.click(screen.getByText('Back to Create'))
  expect(screen.getByText('/create')).toBeTruthy()
})

it('leaves the worker running after five minutes without a terminal result', async () => {
  const onError = vi.fn()
  const poll = vi
    .spyOn(mindMapService, 'pollJobStatus')
    .mockResolvedValue({ status: 'running', progress_percent: 60 })
  const cancel = vi.spyOn(mindMapService, 'cancelJob')
  view({ jobId: 'job', onError })
  vi.setSystemTime(Date.now() + 301000)
  await tick(1000)
  expect(onError).toHaveBeenCalledWith(expect.stringContaining('still processing'))
  expect(poll).not.toHaveBeenCalled()
  expect(cancel).not.toHaveBeenCalled()
})

it.each([false, true])(
  'preserves a rejected regeneration and returns to the editor (callback %s)',
  async (callback) => {
    const onCancel = callback ? vi.fn() : undefined
    vi.spyOn(mindMapService, 'pollJobStatus').mockResolvedValue({
      status: 'rejected',
      progress_percent: 5,
    })
    view({ jobId: 'job', existingNodes: [{ id: 'root' }], onCancel })
    await tick(1000)
    expect(screen.getByText(/existing mind map has been preserved/)).toBeTruthy()
    fireEvent.click(screen.getByText('Return to Mind Map'))
    if (callback) expect(onCancel).toHaveBeenCalledOnce()
    else expect(screen.getByText('/editor/map')).toBeTruthy()
  },
)

it('uses the server job after an ambiguous dispatch and resumes polling after cancellation fails', async () => {
  let rejectDispatch
  vi.spyOn(mindMapService, 'generateMap').mockImplementation(
    () =>
      new Promise((_, reject) => {
        rejectDispatch = reject
      }),
  )
  vi.spyOn(mindMapService, 'getMapById').mockResolvedValue({
    latest_job_id: 'recovered',
    latest_job_status: 'running',
  })
  const cancel = vi.spyOn(mindMapService, 'cancelJob').mockRejectedValue(new Error('Worker busy'))
  const poll = vi
    .spyOn(mindMapService, 'pollJobStatus')
    .mockResolvedValue({ status: 'running', progress_percent: 52 })
  view({ initialParams: { topic: 'Trees' } })
  fireEvent.click(screen.getByRole('button', { name: /cancel/i }))
  fireEvent.click(screen.getByText('Confirm cancel'))
  await act(async () => rejectDispatch(new Error('Connection closed')))
  expect(cancel).toHaveBeenCalledWith('map', 'recovered', { delete_empty_draft: true })
  expect(screen.getByText('Worker busy')).toBeTruthy()
  await tick(1000)
  expect(poll).toHaveBeenCalledWith('map', 'recovered')
})

it('hands off to dashboard and clears the scheduled poll', async () => {
  const poll = vi.spyOn(mindMapService, 'pollJobStatus')
  view({ jobId: 'job' })
  fireEvent.click(screen.getByText('Run in background'))
  await tick(3000)
  expect(screen.getByText('/dashboard')).toBeTruthy()
  expect(poll).not.toHaveBeenCalled()
})

it('starts the worker job and opens the generated graph when metadata is unavailable', async () => {
  vi.spyOn(mindMapService, 'generateMap').mockResolvedValue({ job_id: 'started' })
  const job = { status: 'completed', progress_percent: 100 }
  const poll = vi.spyOn(mindMapService, 'pollJobStatus').mockResolvedValue(job)
  const graph = { nodes: [{ id: 'root' }], edges: [] }
  vi.spyOn(mindMapService, 'getMapGraph').mockResolvedValue(graph)
  vi.spyOn(mindMapService, 'getMapById').mockRejectedValue(new Error('metadata unavailable'))
  const onComplete = vi.fn()
  view({ initialParams: { topic: 'Trees' }, onComplete })
  await tick(0)
  await tick(1000)
  expect(poll).toHaveBeenCalledWith('map', 'started')
  expect(onComplete).toHaveBeenCalledWith({ mapId: 'map', graphData: graph, mapData: null, job })
})

it('cancels a draft and returns to the create route without a caller callback', async () => {
  const cancel = vi.spyOn(mindMapService, 'cancelJob').mockResolvedValue({})
  view({ jobId: 'job' })
  fireEvent.click(screen.getByRole('button', { name: /cancel/i }))
  fireEvent.click(screen.getByText('Confirm cancel'))
  await tick(0)
  expect(cancel).toHaveBeenCalledWith('map', 'job', { delete_empty_draft: true })
  expect(screen.getByText('/create')).toBeTruthy()
})
