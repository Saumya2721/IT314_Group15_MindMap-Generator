// @vitest-environment jsdom
import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import VersionHistoryPanel from '../components/history/VersionHistoryPanel'
import AdminPage from '../pages/admin/AdminPage'
import AdminPipelineConfigPage from '../pages/admin/AdminPipelineConfigPage'
import MemoryPage from '../pages/memory/MemoryPage'
import { adminService } from '../services/adminService'
import { memoryService } from '../services/memoryService'
import { mindMapService } from '../services/mindMapService'

vi.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: null }) }))
vi.mock('../services/memoryService', () => ({
  memoryService: {
    getMemories: vi.fn(),
    updateMemoryContent: vi.fn(),
    toggleMemoryActive: vi.fn(),
    deleteMemory: vi.fn(),
    exportAllMemories: vi.fn(),
  },
}))
vi.mock('../services/adminService', () => ({
  adminService: {
    getPipelineConfig: vi.fn(),
    updatePipelineConfig: vi.fn(),
    getUsers: vi.fn(),
    getAnalytics: vi.fn(),
    getAuditLogs: vi.fn(),
    setUserStatus: vi.fn(),
    deleteUser: vi.fn(),
  },
}))
vi.mock('../services/mindMapService', () => ({ mindMapService: { getSnapshotDetail: vi.fn() } }))
vi.mock('@xyflow/react', () => ({
  ReactFlowProvider: ({ children }) => children,
  ReactFlow: ({ nodes, children }) => (
    <div aria-label="Graph preview">
      {nodes.map((node) => (
        <span key={node.id}>{node.data.label}</span>
      ))}
      {children}
    </div>
  ),
  Background: () => null,
  Controls: () => null,
  MiniMap: () => null,
}))

function page(element) {
  return render(
    <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      {element}
    </MemoryRouter>,
  )
}

beforeEach(() => vi.resetAllMocks())
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

const globalMemory = {
  id: 'global-1',
  content: 'Show examples',
  is_active: true,
  scope: 'global',
  kind: 'preference',
}
const mapMemory = {
  id: 'map-1-memory',
  content: 'Use three levels',
  is_active: false,
  scope: 'map',
  map_id: 'map-1',
  map_name: 'Trees',
}

describe('long-term memory page', () => {
  it('loads both scopes, edits a record and updates the active toggle from click and keyboard', async () => {
    memoryService.getMemories.mockResolvedValue([globalMemory, mapMemory])
    const { container } = page(<MemoryPage />)
    expect(container.querySelectorAll('.memory-skeleton-card')).toHaveLength(3)
    expect(await screen.findByText(globalMemory.content)).toBeTruthy()
    expect(screen.queryByText(mapMemory.content)).toBeNull()
    expect(memoryService.getMemories).toHaveBeenCalledExactlyOnceWith('all')
    fireEvent.click(screen.getByText(globalMemory.content))
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '   ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
    expect(memoryService.updateMemoryContent).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    fireEvent.click(screen.getByText(globalMemory.content))
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '  Use visuals  ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
    expect(await screen.findByText('Use visuals')).toBeTruthy()
    expect(memoryService.updateMemoryContent).toHaveBeenCalledWith('global-1', 'Use visuals')
    fireEvent.click(screen.getByRole('switch'))
    await waitFor(() =>
      expect(screen.getByRole('switch').getAttribute('aria-checked')).toBe('false'),
    )
    fireEvent.click(screen.getByRole('tab', { name: /Map-Scoped/ }))
    expect(screen.getByText(mapMemory.content)).toBeTruthy()
    expect(screen.getByRole('link', { name: /Trees/ }).getAttribute('href')).toBe('/editor/map-1')
    fireEvent.keyDown(screen.getByRole('switch'), { key: 'Enter' })
    await waitFor(() =>
      expect(screen.getByRole('switch').getAttribute('aria-checked')).toBe('true'),
    )
    expect(memoryService.toggleMemoryActive.mock.calls).toEqual([
      ['global-1', false],
      ['map-1-memory', true],
    ])
    fireEvent.click(screen.getByRole('tab', { name: /Global Preferences/ }))
    expect(screen.getByText('Use visuals')).toBeTruthy()
  })

  it('requires deletion confirmation and removes the correct row after success', async () => {
    memoryService.getMemories.mockResolvedValue([globalMemory])
    page(<MemoryPage />)
    await screen.findByText(globalMemory.content)
    fireEvent.click(screen.getByRole('button', { name: 'Delete memory' }))
    expect(screen.getByText('Delete Memory?')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(memoryService.deleteMemory).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Delete memory' }))
    fireEvent.click(screen.getByRole('heading', { name: 'Delete Memory?' }))
    fireEvent.click(
      within(
        screen.getByRole('heading', { name: 'Delete Memory?' }).closest('.memory-modal-dialog'),
      ).getByRole('button', { name: 'Delete Memory' }),
    )
    expect(await screen.findByText(/No global agent memories/)).toBeTruthy()
    expect(memoryService.deleteMemory).toHaveBeenCalledExactlyOnceWith('global-1')
    fireEvent.click(screen.getByRole('tab', { name: /Map-Scoped/ }))
    expect(screen.getByText(/No map-scoped memories/)).toBeTruthy()
  })

  it('downloads a JSON bundle and resets the export button after failure', async () => {
    const download = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () {
      download.push([this.getAttribute('download'), this.getAttribute('href')])
    })
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    memoryService.getMemories.mockRejectedValue(new Error('Cannot fetch'))
    memoryService.exportAllMemories
      .mockResolvedValueOnce({ memories: [globalMemory] })
      .mockRejectedValueOnce(new Error('Export denied'))
    page(<MemoryPage />)
    expect(await screen.findByText(/No global agent memories/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /Export All Memories/ }))
    await waitFor(() => expect(download).toHaveLength(1))
    expect(download[0][0]).toMatch(/^mindweave-memory-export-\d{4}-\d{2}-\d{2}\.json$/)
    const body = decodeURIComponent(download[0][1].split(',')[1])
    expect(JSON.parse(body)).toEqual({ memories: [globalMemory] })
    fireEvent.click(screen.getByRole('button', { name: /Export All Memories/ }))
    await waitFor(() =>
      expect(error.mock.calls.some(([text]) => text === 'GDPR export failed:')).toBe(true),
    )
    expect(screen.getByRole('button', { name: /Export All Memories/ }).disabled).toBe(false)
  })

  it('leaves a memory unchanged when edit, disable, or delete is rejected', async () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    memoryService.getMemories.mockResolvedValue([globalMemory])
    memoryService.updateMemoryContent.mockRejectedValue(new Error('Cannot edit'))
    memoryService.toggleMemoryActive.mockRejectedValue(new Error('Cannot disable'))
    memoryService.deleteMemory.mockRejectedValue(new Error('Cannot delete'))
    page(<MemoryPage />)
    fireEvent.click(await screen.findByText(globalMemory.content))
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Changed' } })
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Save Changes' })))
    expect(screen.getByRole('textbox').value).toBe('Changed')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await act(async () => fireEvent.click(screen.getByRole('switch')))
    expect(screen.getByRole('switch').getAttribute('aria-checked')).toBe('true')
    fireEvent.click(screen.getByRole('button', { name: 'Delete memory' }))
    const confirmation = screen
      .getByRole('heading', { name: 'Delete Memory?' })
      .closest('.memory-modal-dialog')
    await act(async () =>
      fireEvent.click(within(confirmation).getByRole('button', { name: 'Delete Memory' })),
    )
    expect(screen.getByText(globalMemory.content)).toBeTruthy()
    expect(screen.queryByText('Delete Memory?')).toBeNull()
    expect(error).toHaveBeenCalledTimes(3)
  })
})

describe('pipeline settings page', () => {
  it('normalizes legacy values, supports staged changes and applies them as typed settings', async () => {
    adminService.getPipelineConfig.mockResolvedValue({
      ENABLE_TWO_PASS: true,
      RESEARCH_ENGINE: 'subgraph',
      IMAGE_EXTRACTOR: 'gemini',
      llm: {
        provider: 'groq',
        model: 'initial-model',
        hyperparameters: { temperature: 0.3, max_output_tokens: 7000 },
      },
      flags: { langsmith_tracing: false },
    })
    adminService.updatePipelineConfig.mockImplementation(async (payload) => payload)
    page(<AdminPipelineConfigPage />)
    expect(screen.getByText('Loading pipeline feature flags...')).toBeTruthy()
    const apply = await screen.findByRole('button', { name: /Apply Configuration/ })
    const provider = screen.getByLabelText('Active Provider')
    expect(apply.disabled).toBe(true)
    expect(screen.getByLabelText('Base Model Target').value).toBe('initial-model')
    fireEvent.change(provider, { target: { value: 'mock' } })
    expect(apply.disabled).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: 'Reset Changes' }))
    expect(provider.value).toBe('groq')
    expect(apply.disabled).toBe(true)
    fireEvent.change(provider, { target: { value: 'openai' } })
    fireEvent.change(screen.getByLabelText('Base Model Target'), { target: { value: 'gpt-4o' } })
    fireEvent.change(screen.getByLabelText('Temperature (Creativity)'), {
      target: { value: '0.55' },
    })
    fireEvent.change(screen.getByLabelText('Max Output Tokens'), { target: { value: '5500' } })
    fireEvent.click(screen.getByRole('checkbox', { name: 'Toggle LANGSMITH_TRACING' }))
    fireEvent.click(screen.getByRole('checkbox', { name: 'Toggle ENABLE_TWO_PASS' }))
    fireEvent.click(screen.getByRole('radio', { name: 'inline' }))
    fireEvent.click(screen.getByRole('radio', { name: 'tesseract' }))
    fireEvent.click(apply)
    expect(await screen.findByText(/Pipeline settings saved successfully/)).toBeTruthy()
    expect(adminService.updatePipelineConfig).toHaveBeenCalledWith({
      enable_two_pass: false,
      research_engine: 'inline',
      image_extractor: 'tesseract',
      llm_provider: 'openai',
      llm_model: 'gpt-4o',
      temperature: 0.55,
      max_output_tokens: 5500,
      langsmith_tracing: true,
    })
    expect(screen.getByRole('button', { name: /Apply Configuration/ }).disabled).toBe(true)
  })

  it('shows provider update errors and keeps unsaved changes available to retry', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    adminService.getPipelineConfig.mockResolvedValue({})
    adminService.updatePipelineConfig.mockRejectedValue(new Error('Policy rejected update'))
    page(<AdminPipelineConfigPage />)
    fireEvent.click(await screen.findByRole('radio', { name: 'inline' }))
    fireEvent.click(screen.getByRole('button', { name: /Apply Configuration/ }))
    expect(await screen.findByText('Policy rejected update')).toBeTruthy()
    expect(screen.getByRole('radio', { name: 'inline' }).getAttribute('aria-checked')).toBe('true')
    expect(screen.getByRole('button', { name: /Apply Configuration/ }).disabled).toBe(false)
  })

  it('reports failed initialization without writing a configuration', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    adminService.getPipelineConfig.mockRejectedValue(new Error('Config offline'))
    page(<AdminPipelineConfigPage />)
    expect(await screen.findByText('Failed to load pipeline settings.')).toBeTruthy()
    expect(adminService.updatePipelineConfig).not.toHaveBeenCalled()
  })
})

const newest = {
  id: 'v2',
  version_number: 2,
  label: 'Newest',
  trigger_source: 'manual',
  snapshot_data: { nodes: [{ id: 'a', label: 'Node A', node_type: 'root' }], edges: [] },
}

describe('version history', () => {
  it('sorts versions and previews an inline snapshot or fetches missing detail', async () => {
    mindMapService.getSnapshotDetail.mockResolvedValue({ snapshot_data: { nodes: [], edges: [] } })
    page(
      <VersionHistoryPanel mapId="map-1" snapshots={[{ id: 'v1', version_number: 1 }, newest]} />,
    )
    const [newestRow, oldestRow] = screen.getAllByTestId('version-history-item')
    expect(within(newestRow).getByText('Newest')).toBeTruthy()
    expect(within(oldestRow).getByText('Version 1')).toBeTruthy()
    fireEvent.click(within(newestRow).getByRole('button', { name: 'Preview version' }))
    expect(screen.getByLabelText('Graph preview')).toBeTruthy()
    expect(mindMapService.getSnapshotDetail).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Close preview' }))
    fireEvent.click(
      within(screen.getAllByTestId('version-history-item')[1]).getByRole('button', {
        name: 'Preview version',
      }),
    )
    expect(await screen.findByText('This snapshot has no graph nodes.')).toBeTruthy()
    expect(mindMapService.getSnapshotDetail).toHaveBeenCalledExactlyOnceWith('map-1', 'v1')
  })

  it('restores only after approval and reports a failed deletion', async () => {
    const restore = vi.fn()
    const remove = vi.fn().mockRejectedValue(new Error('Cannot delete snapshot'))
    const close = vi.fn()
    page(
      <VersionHistoryPanel
        mapId="map-1"
        snapshots={[newest]}
        onRestore={restore}
        onDelete={remove}
        onClose={close}
      />,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Delete version' }))
    const deleteDialog = screen.getByRole('dialog', { name: 'Delete snapshot' })
    fireEvent.click(within(deleteDialog).getByRole('button', { name: 'Delete' }))
    expect(await screen.findByText('Cannot delete snapshot')).toBeTruthy()
    expect(remove).toHaveBeenCalledExactlyOnceWith('map-1', 'v2')
    fireEvent.click(within(deleteDialog).getByRole('button', { name: 'Cancel' }))
    fireEvent.click(screen.getByRole('button', { name: 'Restore version' }))
    const restoreDialog = screen.getByRole('dialog', { name: 'Restore snapshot' })
    expect(restore).not.toHaveBeenCalled()
    fireEvent.click(within(restoreDialog).getByRole('button', { name: 'Restore Version' }))
    await waitFor(() => expect(close).toHaveBeenCalledOnce())
    expect(restore).toHaveBeenCalledExactlyOnceWith('map-1', 'v2')
  })

  it('shows empty and loading states and offers manual snapshot creation', () => {
    const save = vi.fn()
    const { rerender } = render(
      <VersionHistoryPanel mapId="map-1" snapshots={[]} snapshotsLoading onCreateSnapshot={save} />,
    )
    expect(screen.getByText('Loading version history...')).toBeTruthy()
    rerender(<VersionHistoryPanel mapId="map-1" snapshots={[]} onCreateSnapshot={save} />)
    expect(screen.getByText('No versions yet')).toBeTruthy()
    fireEvent.click(screen.getAllByRole('button', { name: 'Save Current Version' })[1])
    expect(save).toHaveBeenCalledExactlyOnceWith('map-1')
  })
})

describe('admin dashboard', () => {
  const user = {
    id: 'u-1',
    name: 'Mira',
    email: 'mira@example.test',
    status: 'active',
    created_at: '2026-11-01',
  }
  const suspended = { id: 'u-2', email: 'lee@example.test', status: 'suspended' }
  const pending = { id: 'u-3', email: 'noor@example.test', status: 'deletion_pending' }

  function configureDirectory(accounts = [user, suspended, pending]) {
    adminService.getUsers.mockResolvedValue(accounts)
    adminService.getAnalytics.mockResolvedValue({
      job_failures: { failure_rate: 0.12, completed_jobs: 14, failed_jobs: 2 },
      users: { total_users: 30, active_users_last_7_days: 8, active_users_last_30_days: 17 },
      performance: { avg_generation_latency_seconds: 5.3, avg_chat_turn_latency_seconds: 1.2 },
      map_generation: {
        maps_generated_last_7_days: 15,
        maps_created_per_day: [{ date: '2026-11-03', count: 4 }],
      },
    })
    adminService.getAuditLogs.mockResolvedValue([
      { id: 'log', action: 'ACCOUNT_RESTORED', target_user_id: 'u-2', actor_id: 'admin' },
    ])
  }

  it('shows analytics, pages through accounts, and switches between users and audit entries', async () => {
    configureDirectory()
    const fillers = Array.from({ length: 17 }, (_, i) => ({ id: 'extra-' + i, name: 'Extra ' + i }))
    adminService.getUsers.mockImplementation(async (_, offset) =>
      offset === 0 ? [user, suspended, pending, ...fillers] : [],
    )
    page(<AdminPage />)
    expect(await screen.findByText('Mira')).toBeTruthy()
    expect(screen.getByLabelText('Daily generation counts, UTC')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Previous' }).disabled).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText('No user accounts registered.')).toBeTruthy()
    expect(adminService.getUsers).toHaveBeenLastCalledWith(20, 20)
    expect(screen.getByRole('button', { name: 'Next' }).disabled).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: 'Previous' }))
    expect(await screen.findByText('Mira')).toBeTruthy()
    fireEvent.click(screen.getByRole('tab', { name: /Audit Logs/ }))
    expect(screen.getByText('ACCOUNT_RESTORED')).toBeTruthy()
    fireEvent.click(screen.getByRole('tab', { name: /User/ }))
    expect(screen.getByText('Mira')).toBeTruthy()
  })

  it.each([
    ['Mira', 'Suspend user access', 'Suspend User', 'u-1', 'suspended'],
    ['lee@example.test', 'Restore user access', 'Unsuspend User', 'u-2', 'active'],
    ['noor@example.test', 'Permanently remove account', 'Delete Account', 'u-3', null],
  ])('requires confirmation to apply an action to %s', async (name, title, confirm, id, status) => {
    configureDirectory()
    adminService.setUserStatus.mockResolvedValue({})
    adminService.deleteUser.mockResolvedValue({})
    page(<AdminPage />)
    await screen.findByText('Mira')
    const row = screen.getByRole('row', { name: new RegExp(name) })
    fireEvent.click(within(row).getByTitle(title))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(adminService.setUserStatus).not.toHaveBeenCalled()
    expect(adminService.deleteUser).not.toHaveBeenCalled()
    fireEvent.click(within(row).getByTitle(title))
    fireEvent.click(screen.getByRole('heading', { name: /Confirm Account/ }))
    fireEvent.click(screen.getByRole('button', { name: confirm, exact: true }))
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: confirm, exact: true })).toBeNull(),
    )
    if (status) {
      expect(adminService.setUserStatus).toHaveBeenCalledExactlyOnceWith(id, status)
    } else {
      expect(adminService.deleteUser).toHaveBeenCalledExactlyOnceWith(id)
    }
    expect(adminService.getUsers).toHaveBeenCalledTimes(2)
  })

  it('keeps the directory usable on a partial load failure and reports a failed deletion', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    configureDirectory()
    adminService.getAnalytics.mockRejectedValue(new Error('Analytics unavailable'))
    adminService.getAuditLogs.mockResolvedValue([])
    adminService.deleteUser.mockRejectedValue(new Error('Deletion unavailable'))
    page(<AdminPage />)
    await screen.findByText('Mira')
    expect(screen.getByRole('alert').textContent).toMatch(/Analytics unavailable/)
    const row = screen.getByRole('row', { name: /Mira/ })
    fireEvent.click(within(row).getByTitle('Permanently remove account'))
    fireEvent.click(screen.getByRole('button', { name: 'Delete Account' }))
    await waitFor(() =>
      expect(screen.getByRole('alert').textContent).toMatch(/Deletion unavailable/),
    )
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Delete Account' })).toBeNull())
    expect(adminService.getUsers).toHaveBeenCalledTimes(2)
    fireEvent.click(screen.getByRole('tab', { name: /Audit Logs/ }))
    expect(screen.getByText('No administrative actions logged yet.')).toBeTruthy()
  })
})
