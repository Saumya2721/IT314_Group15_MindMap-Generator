// @vitest-environment jsdom

import React from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import EdgeInspector from '../components/canvas/EdgeInspector'
import { ExportModal } from '../components/canvas/ExportModal'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

it('edits an edge label without losing its metadata and confirms before removing it', async () => {
  let finishSave
  const onSave = vi.fn(
    () =>
      new Promise((resolve) => {
        finishSave = resolve
      }),
  )
  const onDelete = vi.fn()
  const onClose = vi.fn()
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
  const actions = { onSave, onClose, onDelete }
  const { rerender } = render(<EdgeInspector edge={null} {...actions} />)
  expect(screen.queryByRole('region')).toBeNull()
  rerender(
    <EdgeInspector
      edge={{ id: 'one', data: { relationship_label: 'feeds', category: 'food' } }}
      sourceNode={{ data: { title: 'Forest' } }}
      {...actions}
    />,
  )
  expect(screen.getByText('Forest')).toBeTruthy()
  expect(screen.getByText('Target Node')).toBeTruthy()
  const label = screen.getByRole('textbox', { name: /Edge Label/ })
  expect(label.value).toBe('feeds')
  fireEvent.change(label, { target: { value: '  shelters  ' } })
  fireEvent.submit(label.form)
  expect(screen.getByRole('button', { name: /Saving/ }).disabled).toBe(true)
  expect(onSave).toHaveBeenCalledExactlyOnceWith('one', {
    label: 'shelters',
    relationship_label: 'shelters',
    edge_data: { label: 'shelters', relationship_label: 'shelters', category: 'food' },
  })
  await act(async () => finishSave())
  expect(screen.getByRole('button', { name: /Save/ }).disabled).toBe(false)
  rerender(<EdgeInspector edge={{ id: 'two', label: 'next' }} {...actions} />)
  expect(label.value).toBe('next')
  fireEvent.click(screen.getByTitle('Delete this connection'))
  expect(onDelete).not.toHaveBeenCalled()
  fireEvent.click(screen.getByTitle('Delete this connection'))
  expect(confirm).toHaveBeenCalledTimes(2)
  expect(onDelete).toHaveBeenCalledExactlyOnceWith('two')
  fireEvent.click(screen.getByRole('button', { name: 'Close Edge Inspector' }))
  expect(onClose).toHaveBeenCalledTimes(2)
})

it('configures PDF and PNG exports and locks the controls while the job runs', () => {
  const onExport = vi.fn()
  const onClose = vi.fn()
  const actions = { onExport, onClose }
  const { rerender } = render(<ExportModal mapTitle="Forest ecology" {...actions} />)
  const dialog = screen.getByRole('dialog', { name: 'Export mind map' })
  fireEvent.click(dialog)
  expect(onClose).not.toHaveBeenCalled()
  expect(screen.getByText('Forest ecology')).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Transparent' })).toBeNull()
  fireEvent.click(screen.getByRole('radio', { name: /PDF/ }))
  for (const name of ['Letter', 'Landscape', '2x scale', 'Visible viewport', 'Dark']) {
    fireEvent.click(screen.getByRole('button', { name }))
  }
  fireEvent.click(screen.getByRole('button', { name: 'Export' }))
  expect(onExport).toHaveBeenLastCalledWith({
    format: 'pdf',
    pageSize: 'Letter',
    orientation: 'landscape',
    scale: '2x',
    background: 'dark',
    scope: 'viewport',
  })
  fireEvent.click(screen.getByRole('radio', { name: /PNG/ }))
  expect(screen.queryByRole('button', { name: 'Letter' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Transparent' }))
  fireEvent.click(screen.getByRole('button', { name: 'Export' }))
  expect(onExport).toHaveBeenLastCalledWith(
    expect.objectContaining({
      format: 'png',
      background: 'transparent',
      scope: 'viewport',
    }),
  )
  fireEvent.click(screen.getByRole('radio', { name: /PNG/ }))
  expect(screen.getByRole('button', { name: 'Light' }).getAttribute('aria-pressed')).toBe('true')
  fireEvent.click(dialog.parentElement)
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(onClose).toHaveBeenCalledTimes(2)

  rerender(
    <ExportModal isExporting progress={35.8} errorMessage="Export interrupted" {...actions} />,
  )
  expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('36')
  expect(screen.getByRole('alert').textContent).toBe('Export interrupted')
  expect(screen.getByRole('button', { name: 'Close export dialog' }).disabled).toBe(true)
  expect(screen.getByRole('button', { name: /Exporting/ }).disabled).toBe(true)
  fireEvent.click(dialog.parentElement)
  expect(onClose).toHaveBeenCalledTimes(2)
  expect(onExport).toHaveBeenCalledTimes(2)
})
