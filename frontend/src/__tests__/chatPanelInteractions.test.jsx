// @vitest-environment jsdom

import React from 'react'
import katex from 'katex'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ChatPanel, renderInlineMarkdown, renderMarkdown } from '../components/canvas/ChatPanel'

const root = { id: '11111111-1111-1111-1111-111111111111', label: 'Food chain', node_type: 'root' }
const branch = {
  id: '22222222-2222-2222-2222-222222222222',
  title: 'Consumers',
  node_type: 'branch',
}
const unknown = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'
const scrollIntoView = vi.fn()

beforeEach(() => {
  vi.stubGlobal('HTMLElement', window.HTMLElement)
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
    configurable: true,
    value: scrollIntoView,
  })
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView')
  vi.clearAllMocks()
})

function assistant(id, fields = {}) {
  return { id, role: 'assistant', content: 'Synthesis notes', ...fields }
}

it('opens with focus and submits suggestions with current node context', () => {
  const send = vi.fn()
  const close = vi.fn()
  const { rerender } = render(<ChatPanel isOpen={false} onClose={close} onSendMessage={send} />)
  expect(screen.queryByRole('complementary')).toBeNull()
  rerender(<ChatPanel isOpen selectedNode={root} onClose={close} onSendMessage={send} />)
  const field = screen.getByRole('textbox', { name: 'Chat message' })
  expect(document.activeElement).toBe(field)
  expect(scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth' })
  fireEvent.keyDown(field, { key: 'Enter' })
  expect(send).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: /key frontiers/ }))
  fireEvent.keyDown(field, { key: 'Enter', shiftKey: true })
  expect(send).not.toHaveBeenCalled()
  fireEvent.keyDown(field, { key: 'Enter' })
  expect(send).toHaveBeenLastCalledWith(
    'What are the key concepts and frontiers in this map?',
    root,
  )
  expect(field.value).toBe('')

  fireEvent.click(screen.getByRole('button', { name: 'Remove node context' }))
  fireEvent.click(screen.getByRole('button', { name: /Suggest 3 unexplored/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Send message' }))
  expect(send).toHaveBeenLastCalledWith(
    'Suggest 3 unexplored research branches for expansion.',
    null,
  )
  rerender(<ChatPanel isOpen selectedNode={branch} onClose={close} onSendMessage={send} />)
  fireEvent.change(field, { target: { value: '  Define consumers  ' } })
  fireEvent.keyDown(field, { key: 'Enter' })
  expect(send).toHaveBeenLastCalledWith('Define consumers', branch)
  fireEvent.click(screen.getByRole('button', { name: 'Close chat drawer' }))
  expect(close).toHaveBeenCalledOnce()
})

it('shows job progress, grounding links, research warnings and node citation chips', () => {
  const select = vi.fn()
  const messages = [
    { id: 'user', role: 'user', content: 'How do food chains work?' },
    assistant('result', {
      content:
        '[node:' + root.id + '] and ' + branch.id + ' or ' + unknown + ' [node:' + unknown + ']',
      metadata: {
        cited_node_ids: [root.id, unknown],
        source_refs: ['https://www.example.test/source', 'ftp://archive.test/file', 'unavailable'],
        progress_percent: 130,
        execution_status: 'in_progress',
        research_warnings: ['Some sources unavailable'],
      },
    }),
  ]
  const { container } = render(
    <ChatPanel isOpen nodes={[root, branch, null, {}]} messages={messages} onSelectNode={select} />,
  )
  fireEvent.click(screen.getByTitle('Jump to "Food chain" on canvas'))
  fireEvent.click(screen.getByTitle('Jump to "' + branch.id + '" on canvas'))
  fireEvent.click(screen.getByTitle('Jump to node ' + unknown))
  expect(select.mock.calls.flat()).toEqual([root, branch, unknown])
  expect(screen.getByRole('link', { name: /example.test/ }).getAttribute('href')).toBe(
    'https://www.example.test/source',
  )
  expect(screen.getAllByRole('link')).toHaveLength(1)
  expect(screen.getByText('ftp://archive.test/file')).toBeTruthy()
  expect(screen.getByText('unavailable')).toBeTruthy()
  expect(screen.getByText('130%')).toBeTruthy()
  expect(screen.getByText('Synthesizing branch')).toBeTruthy()
  expect(screen.getByText('Some sources unavailable')).toBeTruthy()
  expect(container.querySelector('[style*="width: 100%"][style*="transition"]').style.width).toBe(
    '100%',
  )
  expect(screen.getByText('[concept]')).toBeTruthy()
})

it('decodes stored action proposals and supports confirm, dismiss, and retry callbacks', () => {
  const confirm = vi.fn()
  const dismiss = vi.fn()
  const retry = vi.fn()
  const action = { instruction: 'Add decomposers' }
  render(
    <ChatPanel
      isOpen
      isSending
      chatError="Queue unavailable"
      onRetry={retry}
      onConfirmAction={confirm}
      onDismissAction={dismiss}
      messages={[
        assistant('confirm', {
          proposed_action: JSON.stringify(JSON.stringify(action)),
          metadata: 'invalid',
        }),
        assistant('dismiss', { proposed_action: 'invalid' }),
        assistant('applied', { proposed_action: action, is_confirmed: true }),
        assistant('rejected', {
          proposed_action: action,
          metadata: '{"execution_status":"rejected"}',
        }),
      ]}
    />,
  )
  fireEvent.click(screen.getAllByRole('button', { name: /Confirm$/ })[0])
  fireEvent.click(screen.getAllByRole('button', { name: /Dismiss$/ })[1])
  fireEvent.click(screen.getByRole('button', { name: /Retry$/ }))
  expect(confirm).toHaveBeenCalledWith('confirm', action)
  expect(dismiss).toHaveBeenCalledWith('dismiss')
  expect(retry).toHaveBeenCalledOnce()
  expect(screen.getByText('Action Confirmed & Applied')).toBeTruthy()
  expect(screen.getByText('Proposal Dismissed')).toBeTruthy()
  expect(screen.getByText('Assistant is synthesizing...')).toBeTruthy()
  expect(screen.getByRole('alert').textContent).toMatch(/Queue unavailable/)
  expect(screen.getByRole('button', { name: 'Send message' }).disabled).toBe(true)
})

it('renders fenced code, headings, incomplete table rows, and display math', () => {
  const fence = String.fromCharCode(96).repeat(3)
  const text = [
    '## Synthesis',
    '| Label | Value |',
    '|---|---',
    '| Photosynthesis |',
    '',
    '| unformatted table row |',
    '',
    fence + 'js',
    'const answer = 42',
    fence,
    '$$',
    'x^2',
    '$$',
    '$$y^2$$',
    '',
    fence,
    'unfinished code',
  ].join('\n')
  const { container } = render(<div>{renderMarkdown(text)}</div>)
  expect(screen.getByRole('heading', { name: 'Synthesis' })).toBeTruthy()
  expect(screen.getByRole('columnheader', { name: 'Label' })).toBeTruthy()
  expect(screen.getAllByRole('cell').map((cell) => cell.textContent)).toEqual([
    'Photosynthesis',
    '',
  ])
  expect(screen.getByText('| unformatted table row |')).toBeTruthy()
  expect(container.querySelector('pre[data-language="js"]').textContent).toBe('const answer = 42')
  expect(container.querySelectorAll('.chat-math-display')).toHaveLength(2)
  expect(container.querySelector('pre:not([data-language])').textContent).toBe('unfinished code')
})

it('renders a historical node reference and closes truncated mathematical delimiters', () => {
  const { container } = render(
    <div>
      {renderMarkdown('**Previous concept** [node:' + unknown + ']')}
      {renderMarkdown('$$\nz^2')}
      {renderInlineMarkdown('Available \\(a+b')}
      {renderInlineMarkdown('Available \\[c+d')}
      {renderInlineMarkdown('Available $$e+f')}
    </div>,
  )
  expect(screen.getByText('Previous concept').closest('.chat-node-pill--stale')).toBeTruthy()
  expect(screen.queryByRole('button')).toBeNull()
  expect(container.querySelectorAll('.chat-math-inline')).toHaveLength(1)
  expect(container.querySelectorAll('.chat-math-display')).toHaveLength(3)
})

it('preserves readable formula text if the math renderer throws', () => {
  vi.spyOn(katex, 'renderToString').mockImplementation(() => {
    throw new Error('renderer unavailable')
  })
  const { container } = render(<div>{renderInlineMarkdown('Result: $a+b$')}</div>)
  expect(screen.getByText('a+b').tagName).toBe('CODE')
  expect(container.querySelector('.chat-math-fallback').textContent).toBe('a+b')
  vi.restoreAllMocks()
})
