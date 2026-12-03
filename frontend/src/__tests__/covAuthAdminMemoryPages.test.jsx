// @vitest-environment jsdom
import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act, cleanup } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'

import { AuthProvider } from '../context/AuthContext'
import { MindMapProvider } from '../context/MindMapContext'
import { authService } from '../services/authService'
import { mindMapService } from '../services/mindMapService'
import { adminService } from '../services/adminService'
import { memoryService } from '../services/memoryService'

import { Button } from '../components/common/Button'
import { AppFooter } from '../components/layout/AppFooter'
import { AppHeader } from '../components/layout/AppHeader'
import { AdminErrorBoundary } from '../pages/admin/AdminErrorBoundary'
import AdminPage from '../pages/admin/AdminPage'
import AdminPipelineConfigPage from '../pages/admin/AdminPipelineConfigPage'
import MemoryPage from '../pages/memory/MemoryPage'
import LoginPage from '../pages/LoginPage'
import ResetPasswordPage from '../pages/ResetPasswordPage'
import OAuthCallbackPage from '../pages/OAuthCallbackPage'
import GeneratingPage from '../pages/GeneratingPage'
import App, { AdminRoute } from '../App'

// Ensure ResizeObserver exists for any ReactFlow subcomponents rendered via GeneratingPage
if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class ResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
}

vi.mock('../components/canvas/MindMapCanvas', () => ({
  MindMapCanvas: ({ toastMessage }) => (
    <div data-testid="mock-canvas">{toastMessage && <div>{toastMessage}</div>}</div>
  ),
}))

function renderWithProviders(ui, { route = '/' } = {}) {
  return render(
    <AuthProvider>
      <MindMapProvider>
        <MemoryRouter initialEntries={[route]}>{ui}</MemoryRouter>
      </MindMapProvider>
    </AuthProvider>,
  )
}

describe('Coverage: Common & Layout Components (Button, AppFooter, AppHeader)', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(authService, 'getCurrentUser').mockReturnValue({
      id: 'admin-1',
      name: 'Admin User',
      email: 'admin@mindweave.craft',
      role: 'admin',
    })
    vi.spyOn(authService, 'getMe').mockResolvedValue({
      success: true,
      user: {
        id: 'admin-1',
        name: 'Admin User',
        email: 'admin@mindweave.craft',
        role: 'admin',
      },
    })
    vi.spyOn(authService, 'logout').mockResolvedValue({ success: true })
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('Button renders primary, secondary, and ghost variants', () => {
    const { rerender } = render(<Button>Primary</Button>)
    expect(screen.getByRole('button', { name: 'Primary' }).className).toContain('btn-primary')

    rerender(
      <Button variant="secondary" className="extra">
        Secondary
      </Button>,
    )
    expect(screen.getByRole('button', { name: 'Secondary' }).className).toContain('btn-secondary')
    expect(screen.getByRole('button', { name: 'Secondary' }).className).toContain('extra')

    rerender(<Button variant="ghost">Ghost</Button>)
    expect(screen.getByRole('button', { name: 'Ghost' }).className).toContain('btn-ghost')
  })

  it('AppFooter handles hover events on Archive link', () => {
    render(
      <MemoryRouter>
        <AppFooter />
      </MemoryRouter>,
    )
    const link = screen.getByRole('link', { name: 'Archive' })
    fireEvent.mouseOver(link)
    expect(link.style.color).toBe('var(--on-surface)')
    fireEvent.mouseOut(link)
    expect(link.style.color).toBe('var(--outline)')
  })

  it('AppHeader toggles user dropdown, closes on outside click, shows Admin link, and logs out', async () => {
    render(
      <AuthProvider>
        <MemoryRouter initialEntries={['/dashboard']}>
          <AppHeader />
        </MemoryRouter>
      </AuthProvider>,
    )

    const menuBtn = screen.getByRole('button', { name: 'User account menu' })
    fireEvent.click(menuBtn)
    expect(screen.getByText('Admin Panel')).toBeTruthy()

    // Outside click closes dropdown
    fireEvent.mouseDown(document.body)
    expect(screen.queryByText('Admin Panel')).toBeNull()

    // Reopen and click logout
    fireEvent.click(menuBtn)
    fireEvent.click(screen.getByRole('button', { name: /Log Out/i }))
    await waitFor(() => expect(authService.logout).toHaveBeenCalled())
  })
})

describe('Coverage: AdminErrorBoundary, AdminPage, AdminPipelineConfigPage', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(authService, 'getCurrentUser').mockReturnValue({
      id: 'admin-1',
      name: 'Admin',
      email: 'admin@test.com',
      role: 'admin',
    })
    vi.spyOn(authService, 'getMe').mockResolvedValue({
      success: true,
      user: { id: 'admin-1', name: 'Admin', email: 'admin@test.com', role: 'admin' },
    })
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('AdminErrorBoundary catches child errors and recovers on Retry Loading', () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    let shouldThrow = true
    function FlakyChild() {
      if (shouldThrow) throw new Error('Boom')
      return <div>Recovered Content</div>
    }

    render(
      <AdminErrorBoundary>
        <FlakyChild />
      </AdminErrorBoundary>,
    )
    expect(screen.getByRole('alert')).toBeTruthy()
    expect(screen.getByText(/Administrative Panel Encountered an Issue/i)).toBeTruthy()

    shouldThrow = false
    fireEvent.click(screen.getByRole('button', { name: 'Retry Loading' }))
    expect(screen.getByText('Recovered Content')).toBeTruthy()
    errSpy.mockRestore()
  })

  it('AdminPage covers analytics, users directory, suspend/unsuspend/delete modals, pagination, errors, and audit logs', async () => {
    const usersPage1 = Array.from({ length: 20 }, (_, i) => ({
      id: `u-${i}`,
      name: i === 0 ? 'Active User' : i === 1 ? 'Suspended User' : `User ${i}`,
      email: `user${i}@test.com`,
      status: i === 1 ? 'suspended' : i === 2 ? 'deletion_pending' : 'active',
      created_at: i === 0 ? '2026-01-15T10:00:00Z' : null,
      map_count: i,
    }))
    const analyticsData = {
      map_generation: {
        maps_generated_last_7_days: 42,
        total_generations: 100,
        maps_created_per_day: [{ date: '2026-06-10', count: 5 }],
      },
      job_failures: { failure_rate: 0.05, completed_jobs: 95, failed_jobs: 5 },
      performance: { avg_generation_latency_seconds: 3.14, avg_chat_turn_latency_seconds: 0.75 },
      users: { active_users_last_7_days: 10, total_users: 50, active_users_last_30_days: 30 },
    }
    const logsData = [
      {
        id: 'log-1',
        action: 'user_suspended',
        created_at: '2026-06-10T10:00:00Z',
        target_user_id: 'u-1',
        actor_id: 'admin-1',
      },
    ]

    vi.spyOn(adminService, 'getUsers')
      .mockResolvedValueOnce(usersPage1)
      .mockResolvedValueOnce([{ id: 'u-20', email: 'u20@test.com', status: 'active' }])
      .mockResolvedValueOnce(usersPage1)
      .mockResolvedValueOnce(usersPage1)
      .mockResolvedValueOnce(usersPage1)
      .mockResolvedValueOnce(usersPage1)
    vi.spyOn(adminService, 'getAnalytics').mockResolvedValue(analyticsData)
    vi.spyOn(adminService, 'getAuditLogs').mockResolvedValue(logsData)
    vi.spyOn(adminService, 'setUserStatus')
      .mockResolvedValueOnce({ ok: true })
      .mockResolvedValueOnce({ ok: true })
    vi.spyOn(adminService, 'deleteUser').mockRejectedValueOnce(new Error('Delete err'))

    render(
      <AuthProvider>
        <MemoryRouter>
          <AdminPage />
        </MemoryRouter>
      </AuthProvider>,
    )

    await waitFor(() => expect(screen.getByText('Active User')).toBeTruthy())
    expect(screen.getByText('42')).toBeTruthy()
    expect(screen.getByText('5.0%')).toBeTruthy()
    expect(screen.getByText('3.14s')).toBeTruthy()
    expect(screen.getByText('0.75s')).toBeTruthy()

    // Pagination Next & Previous
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await waitFor(() => expect(screen.getAllByText('u20@test.com').length).toBeGreaterThan(0))
    fireEvent.click(screen.getByRole('button', { name: 'Previous' }))
    await waitFor(() => expect(screen.getByText('Active User')).toBeTruthy())

    // Suspend modal -> cancel, then confirm
    fireEvent.click(screen.getAllByRole('button', { name: /Suspend/i })[0])
    expect(screen.getByText('Confirm Account Suspension')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByText('Confirm Account Suspension')).toBeNull()

    fireEvent.click(screen.getAllByRole('button', { name: /Suspend/i })[0])
    fireEvent.click(screen.getByRole('button', { name: 'Suspend User' }))
    await waitFor(() => expect(adminService.setUserStatus).toHaveBeenCalledWith('u-0', 'suspended'))

    // Unsuspend modal -> confirm
    fireEvent.click(screen.getByRole('button', { name: /Unsuspend/i }))
    expect(screen.getByText('Confirm Account Reactivation')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Unsuspend User' }))
    await waitFor(() => expect(adminService.setUserStatus).toHaveBeenCalledWith('u-1', 'active'))

    // Delete modal -> error branch
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    fireEvent.click(document.querySelector('.btn-admin-action.delete'))
    expect(screen.getByText('Confirm Account Deletion')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Delete Account' }))
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('Delete err'))
    errSpy.mockRestore()

    // Audit Logs tab, then switch back to Users Directory
    fireEvent.click(screen.getByRole('tab', { name: /Audit Logs/i }))
    expect(screen.getByText('user_suspended')).toBeTruthy()
    fireEvent.click(screen.getByRole('tab', { name: /Users Directory/i }))
    expect(screen.getByText('Active User')).toBeTruthy()
  })

  it('AdminPage shows empty states when users/logs are empty', async () => {
    vi.spyOn(adminService, 'getUsers').mockRejectedValueOnce(new Error('Load err'))
    vi.spyOn(adminService, 'getAnalytics').mockRejectedValueOnce(new Error('Stats err'))
    vi.spyOn(adminService, 'getAuditLogs').mockResolvedValueOnce([])

    render(
      <AuthProvider>
        <MemoryRouter>
          <AdminPage />
        </MemoryRouter>
      </AuthProvider>,
    )

    await waitFor(() => expect(screen.getByText('No user accounts registered.')).toBeTruthy())
    expect(screen.getByRole('alert').textContent).toContain('Load err')

    fireEvent.click(screen.getByRole('tab', { name: /Audit Logs/i }))
    expect(screen.getByText('No administrative actions logged yet.')).toBeTruthy()
  })

  it('AdminPipelineConfigPage covers load, field updates, reset, save success, and error paths', async () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    vi.spyOn(adminService, 'getPipelineConfig')
      .mockRejectedValueOnce(new Error('Config load failed'))
      .mockResolvedValueOnce({
        ENABLE_TWO_PASS: true,
        RESEARCH_ENGINE: 'subgraph',
        IMAGE_EXTRACTOR: 'gemini',
        llm_provider: 'groq',
        llm_model: 'openai/gpt-oss-20b',
        temperature: 0.3,
        max_output_tokens: 4000,
        langsmith_tracing: false,
      })

    const { unmount } = render(
      <AuthProvider>
        <MemoryRouter>
          <AdminPipelineConfigPage />
        </MemoryRouter>
      </AuthProvider>,
    )

    await waitFor(() =>
      expect(screen.getByRole('alert').textContent).toContain('Failed to load pipeline settings'),
    )
    unmount()

    vi.spyOn(adminService, 'updatePipelineConfig')
      .mockRejectedValueOnce(new Error('Save failed'))
      .mockResolvedValueOnce({
        enable_two_pass: false,
        research_engine: 'inline',
        image_extractor: 'tesseract',
        llm_provider: 'openai',
        llm_model: 'gpt-4o',
        temperature: 0.7,
        max_output_tokens: 6000,
        langsmith_tracing: true,
      })

    render(
      <AuthProvider>
        <MemoryRouter>
          <AdminPipelineConfigPage />
        </MemoryRouter>
      </AuthProvider>,
    )

    await waitFor(() => expect(screen.getByLabelText('Active Provider')).toBeTruthy())

    // Modify fields
    fireEvent.change(screen.getByLabelText('Active Provider'), { target: { value: 'openai' } })
    fireEvent.change(screen.getByLabelText('Base Model Target'), { target: { value: 'gpt-4o' } })
    fireEvent.change(screen.getByLabelText('Temperature (Creativity)'), {
      target: { value: '0.7' },
    })
    fireEvent.change(screen.getByLabelText('Max Output Tokens'), { target: { value: '6000' } })
    fireEvent.click(screen.getByLabelText('Toggle LANGSMITH_TRACING'))
    fireEvent.click(screen.getByLabelText('Toggle ENABLE_TWO_PASS'))
    fireEvent.click(screen.getByRole('radio', { name: 'inline' }))
    fireEvent.click(screen.getByRole('radio', { name: 'subgraph' }))
    fireEvent.click(screen.getByRole('radio', { name: 'inline' }))
    fireEvent.click(screen.getByRole('radio', { name: 'tesseract' }))

    // Reset Changes restores initial values
    fireEvent.click(screen.getByRole('button', { name: 'Reset Changes' }))
    expect(screen.getByLabelText('Active Provider').value).toBe('groq')

    // Change again and Save (fails first, then succeeds)
    fireEvent.change(screen.getByLabelText('Active Provider'), { target: { value: 'openai' } })
    fireEvent.click(screen.getByRole('button', { name: /Apply Configuration/i }))
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('Save failed'))

    fireEvent.click(screen.getByRole('button', { name: /Apply Configuration/i }))
    await waitFor(() =>
      expect(screen.getByRole('alert').textContent).toContain('Pipeline settings saved'),
    )
    errSpy.mockRestore()
  })
})

describe('Coverage: MemoryPage', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(authService, 'getCurrentUser').mockReturnValue({ id: 'u1', email: 'u@test.com' })
    vi.spyOn(authService, 'getMe').mockResolvedValue({
      success: true,
      user: { id: 'u1', email: 'u@test.com' },
    })
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('MemoryPage covers tabs, inline edit, toggle switch, delete modal, GDPR export, and errors', async () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    const sampleMemories = [
      {
        id: 'mem-1',
        scope: 'global',
        kind: 'preference',
        content: 'Use concise nodes',
        is_active: true,
      },
      {
        id: 'mem-2',
        scope: 'map',
        kind: 'decision',
        content: 'Focus on ML',
        is_active: false,
        map_id: 'm-1',
        map_name: 'ML Map',
      },
    ]
    vi.spyOn(memoryService, 'getMemories').mockResolvedValueOnce(sampleMemories)
    vi.spyOn(memoryService, 'updateMemoryContent')
      .mockRejectedValueOnce(new Error('upd fail'))
      .mockResolvedValueOnce({ ok: true })
    vi.spyOn(memoryService, 'toggleMemoryActive')
      .mockRejectedValueOnce(new Error('tog fail'))
      .mockResolvedValueOnce({ ok: true })
    vi.spyOn(memoryService, 'deleteMemory')
      .mockRejectedValueOnce(new Error('del fail'))
      .mockResolvedValueOnce({ ok: true })
    vi.spyOn(memoryService, 'exportAllMemories')
      .mockRejectedValueOnce(new Error('exp fail'))
      .mockResolvedValueOnce({ items: sampleMemories })
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    render(
      <AuthProvider>
        <MemoryRouter>
          <MemoryPage />
        </MemoryRouter>
      </AuthProvider>,
    )

    await waitFor(() => expect(screen.getByText('Use concise nodes')).toBeTruthy())

    // Inline edit: start -> cancel -> start -> empty ignore -> fail -> succeed
    fireEvent.click(screen.getByText('Use concise nodes'))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('button', { name: 'Save Changes' })).toBeNull()

    fireEvent.click(screen.getByText('Use concise nodes'))
    const textarea = screen.getByDisplayValue('Use concise nodes')
    fireEvent.change(textarea, { target: { value: '   ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
    expect(memoryService.updateMemoryContent).not.toHaveBeenCalled()

    fireEvent.change(textarea, { target: { value: 'Updated memory' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
    await waitFor(() => expect(memoryService.updateMemoryContent).toHaveBeenCalledTimes(1))

    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
    await waitFor(() => expect(screen.getByText('Updated memory')).toBeTruthy())

    // Toggle active via click (fail) & keyboard Enter (succeed)
    const switchEl = screen.getByRole('switch')
    fireEvent.click(switchEl)
    await waitFor(() => expect(memoryService.toggleMemoryActive).toHaveBeenCalledTimes(1))
    fireEvent.keyDown(switchEl, { key: 'Enter' })
    await waitFor(() => expect(screen.getByText('Disabled')).toBeTruthy())

    // GDPR export fail & succeed
    fireEvent.click(screen.getByRole('button', { name: /Export All Memories/i }))
    await waitFor(() => expect(memoryService.exportAllMemories).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByRole('button', { name: /Export All Memories/i }))
    await waitFor(() => expect(memoryService.exportAllMemories).toHaveBeenCalledTimes(2))

    // Switch to Map tab
    fireEvent.click(screen.getByRole('tab', { name: /Map-Scoped Memories/i }))
    expect(screen.getByText('ML Map')).toBeTruthy()

    // Delete modal: open -> backdrop close -> open -> fail -> open -> succeed
    fireEvent.click(screen.getByRole('button', { name: 'Delete memory' }))
    fireEvent.click(document.querySelector('.memory-modal-backdrop'))
    expect(screen.queryByText('Delete Memory?')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: 'Delete memory' }))
    fireEvent.click(screen.getByRole('button', { name: 'Delete Memory' }))
    await waitFor(() => expect(memoryService.deleteMemory).toHaveBeenCalledTimes(1))

    fireEvent.click(screen.getByRole('button', { name: 'Delete memory' }))
    fireEvent.click(screen.getByRole('button', { name: 'Delete Memory' }))
    await waitFor(() => expect(screen.getByText(/No map-scoped memories recorded/i)).toBeTruthy())

    // Switch back to empty global after checking empty map
    fireEvent.click(screen.getByRole('tab', { name: /Global Preferences/i }))
    expect(screen.getByText('Updated memory')).toBeTruthy()
    errSpy.mockRestore()
  })

  it('MemoryPage handles loadMemories failure and empty global state', async () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    vi.spyOn(memoryService, 'getMemories').mockRejectedValueOnce(new Error('load fail'))
    render(
      <AuthProvider>
        <MemoryRouter>
          <MemoryPage />
        </MemoryRouter>
      </AuthProvider>,
    )
    await waitFor(() =>
      expect(screen.getByText(/No global agent memories stored yet/i)).toBeTruthy(),
    )
    errSpy.mockRestore()
  })
})

describe('Coverage: Auth Pages (LoginPage, ResetPasswordPage, OAuthCallbackPage)', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    sessionStorage.clear()
    vi.spyOn(authService, 'getCurrentUser').mockReturnValue(null)
    vi.spyOn(authService, 'getMe').mockResolvedValue({ success: false, status: 401 })
  })

  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('LoginPage covers validation, signin, signup, forgot password, visibility toggles, and Google signin', async () => {
    vi.spyOn(authService, 'forgotPassword')
      .mockResolvedValueOnce({ success: false, error: 'Reset fail' })
      .mockResolvedValueOnce({ success: true, message: 'Reset sent!' })
      .mockRejectedValueOnce(new Error('net'))
    vi.spyOn(authService, 'login')
      .mockResolvedValueOnce({ success: false, error: 'Wrong password' })
      .mockResolvedValueOnce({ success: true, user: { id: 'u1', email: 'a@b.com' } })
    vi.spyOn(authService, 'register')
      .mockResolvedValueOnce({ success: false, error: 'Exists' })
      .mockResolvedValueOnce({ success: true, message: 'Registered!' })
    vi.spyOn(authService, 'loginWithGoogle')
      .mockResolvedValueOnce({ success: false, error: 'Google down' })
      .mockResolvedValueOnce({ success: true, user: { id: 'u2', email: 'g@b.com' } })

    render(
      <AuthProvider>
        <MemoryRouter initialEntries={['/login']}>
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route path="/dashboard" element={<div>Dashboard Target</div>} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>,
    )

    // Forgot password with empty email
    fireEvent.click(screen.getByRole('button', { name: 'Forgot password?' }))
    expect(screen.getByText(/Enter your email address above/i)).toBeTruthy()

    // Submit empty form -> validation errors
    fireEvent.click(screen.getByRole('button', { name: /Log in to workspace/i }))
    expect(screen.getByText('Email address is required.')).toBeTruthy()
    expect(screen.getByText('Password is required.')).toBeTruthy()

    // Invalid email + short password
    fireEvent.change(screen.getByLabelText('Email address'), { target: { value: 'bad-email' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: '123' } })
    fireEvent.click(screen.getByRole('button', { name: /Log in to workspace/i }))
    expect(screen.getByText('Please enter a valid email address.')).toBeTruthy()
    expect(screen.getByText('Password must be at least 6 characters.')).toBeTruthy()

    // Toggle password visibility & Remember Me
    fireEvent.click(screen.getByRole('button', { name: 'Show password' }))
    expect(screen.getByLabelText('Password').type).toBe('text')
    fireEvent.click(screen.getByLabelText('Remember Me'))

    // Forgot password fail, success, throw
    fireEvent.change(screen.getByLabelText('Email address'), { target: { value: 'a@b.com' } })
    fireEvent.click(screen.getByRole('button', { name: 'Forgot password?' }))
    await waitFor(() => expect(screen.getByText('Reset fail')).toBeTruthy())

    fireEvent.click(screen.getByRole('button', { name: 'Forgot password?' }))
    await waitFor(() => expect(screen.getByText('Reset sent!')).toBeTruthy())

    fireEvent.click(screen.getByRole('button', { name: 'Forgot password?' }))
    await waitFor(() => expect(screen.getByText('Unable to request password reset.')).toBeTruthy())

    // Switch to signup mode -> test validation & register fail/success
    fireEvent.click(screen.getByRole('button', { name: 'Sign up' }))
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'secret123' } })
    fireEvent.click(screen.getByRole('button', { name: /Create mindweave account/i }))
    expect(screen.getByText('Full name is required.')).toBeTruthy()
    expect(screen.getByText('Confirm your password.')).toBeTruthy()

    fireEvent.change(screen.getByLabelText('Full Name'), { target: { value: 'Ada' } })
    fireEvent.change(screen.getByLabelText('Confirm Password'), { target: { value: 'mismatch' } })
    fireEvent.click(screen.getByRole('button', { name: 'Show password', hidden: false }))
    fireEvent.click(screen.getByRole('button', { name: /Create mindweave account/i }))
    expect(screen.getByText('Passwords do not match.')).toBeTruthy()

    fireEvent.change(screen.getByLabelText('Confirm Password'), { target: { value: 'secret123' } })
    fireEvent.click(screen.getByRole('button', { name: /Create mindweave account/i }))
    await waitFor(() => expect(screen.getByText('Exists')).toBeTruthy())

    fireEvent.click(screen.getByRole('button', { name: /Create mindweave account/i }))
    await waitFor(() => expect(screen.getByText('Registered!')).toBeTruthy())

    // Google sign-in error, then switch back to signin and test login fail & success
    fireEvent.click(screen.getByRole('button', { name: /Continue with Google/i }))
    await waitFor(() => expect(screen.getByText('Google down')).toBeTruthy())

    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'secret123' } })
    fireEvent.click(screen.getByRole('button', { name: /Log in to workspace/i }))
    await waitFor(() => expect(screen.getByText('Wrong password')).toBeTruthy())

    fireEvent.click(screen.getByRole('button', { name: /Log in to workspace/i }))
    await waitFor(() => expect(screen.getByText('Dashboard Target')).toBeTruthy())
  })

  it('ResetPasswordPage covers hash token, query token, PKCE code, validation, and reset submission', async () => {
    // 1. No token at all + form submit without token + Return to Sign In
    window.location.hash = ''
    const { unmount: u1 } = render(
      <MemoryRouter initialEntries={['/reset-password']}>
        <Routes>
          <Route path="/reset-password" element={<ResetPasswordPage />} />
          <Route path="/login" element={<div>Login Page</div>} />
        </Routes>
      </MemoryRouter>,
    )
    await waitFor(() =>
      expect(screen.getByRole('alert').textContent).toContain('No recovery token'),
    )
    fireEvent.submit(document.querySelector('form.auth-form'))
    expect(screen.getByRole('alert').textContent).toContain('Missing recovery token')
    fireEvent.click(screen.getByRole('button', { name: /Return to Sign In/i }))
    expect(screen.getByText('Login Page')).toBeTruthy()
    u1()

    // 2. PKCE code flow failing, throwing, and succeeding
    vi.spyOn(authService, 'exchangeGoogleCode')
      .mockResolvedValueOnce({ success: false, error: 'Code expired' })
      .mockRejectedValueOnce(new Error('net'))
      .mockResolvedValueOnce({ success: true, token: 'pkce-tok' })

    const { unmount: u2 } = render(
      <MemoryRouter initialEntries={['/reset-password?code=c1']}>
        <ResetPasswordPage />
      </MemoryRouter>,
    )
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('Code expired'))
    u2()

    const { unmount: u3 } = render(
      <MemoryRouter initialEntries={['/reset-password?code=c2']}>
        <ResetPasswordPage />
      </MemoryRouter>,
    )
    await waitFor(() =>
      expect(screen.getByRole('alert').textContent).toContain('Could not verify recovery link'),
    )
    u3()

    const { unmount: u4 } = render(
      <MemoryRouter initialEntries={['/reset-password?code=c3']}>
        <ResetPasswordPage />
      </MemoryRouter>,
    )
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /Update Password/i }).disabled).toBe(false),
    )
    u4()

    // 3. Hash fragment token + full form validation + submit fail/throw/success
    window.location.hash = '#access_token=hash-tok&type=recovery'
    vi.spyOn(authService, 'resetPassword')
      .mockResolvedValueOnce({ success: false, error: 'Expired link' })
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce({ success: true })

    render(
      <MemoryRouter initialEntries={['/reset-password']}>
        <Routes>
          <Route path="/reset-password" element={<ResetPasswordPage />} />
          <Route path="/login" element={<div>Login Target</div>} />
        </Routes>
      </MemoryRouter>,
    )

    // Validation: empty, short, mismatch
    fireEvent.click(screen.getByRole('button', { name: /Update Password/i }))
    expect(screen.getByRole('alert').textContent).toContain('Please enter a new password')

    fireEvent.change(screen.getByLabelText('New Password'), { target: { value: '123' } })
    fireEvent.click(screen.getByRole('button', { name: /Update Password/i }))
    expect(screen.getByRole('alert').textContent).toContain('at least 6 characters')

    fireEvent.change(screen.getByLabelText('New Password'), { target: { value: 'validpass' } })
    fireEvent.change(screen.getByLabelText('Confirm New Password'), { target: { value: 'other' } })
    fireEvent.click(screen.getByRole('button', { name: /Update Password/i }))
    expect(screen.getByRole('alert').textContent).toContain('Passwords do not match')

    // Toggle visibility buttons
    fireEvent.click(screen.getAllByRole('button', { name: 'Show password' })[0])
    fireEvent.click(screen.getAllByRole('button', { name: 'Show password' })[0])

    // Submit fail & throw & success
    fireEvent.change(screen.getByLabelText('Confirm New Password'), {
      target: { value: 'validpass' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Update Password/i }))
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('Expired link'))

    fireEvent.click(screen.getByRole('button', { name: /Update Password/i }))
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('unexpected error'))

    vi.useFakeTimers()
    fireEvent.click(screen.getByRole('button', { name: /Update Password/i }))
    await act(async () => {
      await Promise.resolve()
    })
    expect(screen.getByRole('alert').textContent).toContain('successfully reset')
    act(() => {
      vi.advanceTimersByTime(2100)
    })
    expect(screen.getByText('Login Target')).toBeTruthy()
    window.location.hash = ''
  })

  it('OAuthCallbackPage covers error param, missing code, exchange fail, hydrate fail, and open-redirect-safe success', async () => {
    // 1. OAuth error param
    const { unmount: u1 } = render(
      <AuthProvider>
        <MemoryRouter
          initialEntries={['/auth/callback?error=access_denied&error_description=User+cancelled']}
        >
          <Routes>
            <Route path="/auth/callback" element={<OAuthCallbackPage />} />
            <Route path="/login" element={<div>Login Page</div>} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>,
    )
    await waitFor(() => expect(screen.getByText(/User cancelled/i)).toBeTruthy())
    fireEvent.click(screen.getByRole('button', { name: 'Back to sign in' }))
    expect(screen.getByText('Login Page')).toBeTruthy()
    u1()

    // 2. Missing code
    const { unmount: u2 } = render(
      <AuthProvider>
        <MemoryRouter initialEntries={['/auth/callback']}>
          <OAuthCallbackPage />
        </MemoryRouter>
      </AuthProvider>,
    )
    await waitFor(() => expect(screen.getByText(/No authorization code received/i)).toBeTruthy())
    u2()

    // 3. exchangeGoogleCode fails
    vi.spyOn(authService, 'exchangeGoogleCode').mockResolvedValueOnce({
      success: false,
      error: 'Bad code',
    })
    const { unmount: u3 } = render(
      <AuthProvider>
        <MemoryRouter initialEntries={['/auth/callback?code=c1']}>
          <OAuthCallbackPage />
        </MemoryRouter>
      </AuthProvider>,
    )
    await waitFor(() => expect(screen.getByText('Bad code')).toBeTruthy())
    u3()

    // 4. hydrateFromOAuth fails
    vi.spyOn(authService, 'exchangeGoogleCode').mockResolvedValueOnce({ success: true })
    vi.spyOn(authService, 'getMe').mockResolvedValue({ success: false, status: 401 })
    const { unmount: u4 } = render(
      <AuthProvider>
        <MemoryRouter initialEntries={['/auth/callback?code=c2']}>
          <OAuthCallbackPage />
        </MemoryRouter>
      </AuthProvider>,
    )
    await waitFor(() => expect(screen.getByText(/Session could not be confirmed/i)).toBeTruthy())
    u4()

    // 5. Success with valid stored return path
    sessionStorage.setItem('mindweave_oauth_return_to', '/memory')
    vi.spyOn(authService, 'exchangeGoogleCode').mockResolvedValueOnce({ success: true })
    vi.spyOn(authService, 'getMe').mockResolvedValue({
      success: true,
      user: { id: 'u1', email: 'g@test.com' },
    })
    render(
      <AuthProvider>
        <MemoryRouter initialEntries={['/auth/callback?code=c3']}>
          <Routes>
            <Route path="/auth/callback" element={<OAuthCallbackPage />} />
            <Route path="/memory" element={<div>Memory Target</div>} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>,
    )
    await waitFor(() => expect(screen.getByText('Memory Target')).toBeTruthy())
  })
})

describe('Coverage: GeneratingPage, App.jsx, main.jsx', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(mindMapService, 'getMaps').mockResolvedValue([])
    vi.spyOn(mindMapService, 'getSnapshots').mockResolvedValue([])
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
    window.history.pushState({}, '', '/')
  })

  it('GeneratingPage covers generation -> completion -> editor, regen failure, and /editor/:id active job', async () => {
    vi.spyOn(authService, 'getCurrentUser').mockReturnValue({ id: 'u1', email: 'u@test.com' })
    vi.spyOn(authService, 'getMe').mockResolvedValue({
      success: true,
      user: { id: 'u1', email: 'u@test.com' },
    })

    // 1. /editor/map-99 with active running job -> switches to generating view, then cancels to /create or editor
    vi.spyOn(mindMapService, 'getMapById').mockResolvedValueOnce({
      id: 'map-99',
      title: 'Loaded Map',
      latest_job_status: 'running',
      latest_job_type: 'generate',
      latest_job_id: 'job-99',
    })
    vi.spyOn(mindMapService, 'getMapGraph').mockResolvedValueOnce({
      nodes: [],
      edges: [],
      version: 3,
    })
    vi.spyOn(mindMapService, 'pollJobStatus').mockResolvedValue({
      status: 'completed',
      progress: 100,
      result: { research_warnings: ['Degraded'] },
    })
    vi.spyOn(mindMapService, 'getMapById').mockResolvedValue({
      id: 'map-99',
      title: 'Synthesized Map',
      version: 4,
    })
    vi.spyOn(mindMapService, 'getMapGraph').mockResolvedValue({
      nodes: [{ id: 'n1', label: 'Root', node_type: 'root', pos_x: 0, pos_y: 0 }],
      edges: [],
      version: 4,
    })

    const { unmount } = render(
      <AuthProvider>
        <MindMapProvider>
          <MemoryRouter initialEntries={['/editor/map-99']}>
            <Routes>
              <Route path="/editor/:id" element={<GeneratingPage />} />
              <Route path="/dashboard" element={<div>Dash</div>} />
              <Route path="/create" element={<div>Create</div>} />
            </Routes>
          </MemoryRouter>
        </MindMapProvider>
      </AuthProvider>,
    )

    // Loading state first, then completes to editor
    await waitFor(() => expect(screen.getByDisplayValue('Synthesized Map')).toBeTruthy(), {
      timeout: 4000,
    })

    // Trigger regeneration failure then success -> cancel
    vi.spyOn(mindMapService, 'updateMap').mockResolvedValue({
      id: 'map-99',
      title: 'Synthesized Map',
    })
    vi.spyOn(mindMapService, 'regenerateMap')
      .mockRejectedValueOnce(new Error('Regen boom'))
      .mockResolvedValueOnce({ job_id: 'regen-j2' })
    vi.spyOn(mindMapService, 'pollJobStatus').mockResolvedValue({ status: 'running', progress: 20 })
    vi.spyOn(mindMapService, 'cancelJob').mockResolvedValue({ status: 'cancelled' })

    fireEvent.click(screen.getByRole('button', { name: /Regenerate/i }))
    fireEvent.change(screen.getByPlaceholderText(/Expand on supply chain/i), {
      target: { value: 'Deepen' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Regenerate Graph' }))
    await waitFor(() => expect(screen.getByText('Regen boom')).toBeTruthy())

    fireEvent.click(screen.getByRole('button', { name: /Regenerate/i }))
    fireEvent.change(screen.getByPlaceholderText(/Expand on supply chain/i), {
      target: { value: 'Deepen 2' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Regenerate Graph' }))
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /Cancel regeneration/i })).toBeTruthy(),
    )
    fireEvent.click(screen.getByRole('button', { name: /Cancel regeneration/i }))
    fireEvent.click(screen.getByRole('button', { name: /Confirm cancel/i }))
    await waitFor(() => expect(screen.getByDisplayValue('Synthesized Map')).toBeTruthy())

    // Back to dashboard
    fireEvent.click(screen.getByRole('button', { name: 'Return to Dashboard' }))
    await waitFor(() => expect(screen.getByText('Dash')).toBeTruthy())
    unmount()

    // Initial generation cancel -> navigates to /create
    vi.spyOn(mindMapService, 'generateMap').mockResolvedValue({ job_id: 'init-j1' })
    const { unmount: unmountInit } = render(
      <AuthProvider>
        <MindMapProvider>
          <MemoryRouter
            initialEntries={[{ pathname: '/generating', state: { mapId: 'm-init', topic: 'AI' } }]}
          >
            <Routes>
              <Route path="/generating" element={<GeneratingPage />} />
              <Route path="/create" element={<div>Create</div>} />
            </Routes>
          </MemoryRouter>
        </MindMapProvider>
      </AuthProvider>,
    )
    fireEvent.click(screen.getByRole('button', { name: /Cancel generation/i }))
    fireEvent.click(screen.getByRole('button', { name: /Confirm cancel/i }))
    await waitFor(() => expect(screen.getByText('Create')).toBeTruthy())
    unmountInit()

    // 2. /editor/map-err load error
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    vi.spyOn(mindMapService, 'getMapById').mockRejectedValueOnce(new Error('Map missing'))
    render(
      <AuthProvider>
        <MindMapProvider>
          <MemoryRouter initialEntries={['/editor/map-err']}>
            <Routes>
              <Route path="/editor/:id" element={<GeneratingPage initialPhase="editor" />} />
            </Routes>
          </MemoryRouter>
        </MindMapProvider>
      </AuthProvider>,
    )
    await waitFor(() =>
      expect(errSpy).toHaveBeenCalledWith('Failed to load map graph:', expect.any(Error)),
    )
    errSpy.mockRestore()
  })

  it('App.jsx covers AdminRoute, ProtectedRoute, PublicAuthRoute, and route redirects', async () => {
    // 1. Initializing state
    let resolveMe
    vi.spyOn(authService, 'getCurrentUser').mockReturnValue(null)
    vi.spyOn(authService, 'getMe').mockImplementation(
      () =>
        new Promise((res) => {
          resolveMe = res
        }),
    )

    window.history.pushState({}, '', '/dashboard')
    const { unmount: u1 } = render(<App />)
    expect(screen.getByText(/Restoring cognitive workspace/i)).toBeTruthy()
    resolveMe({ success: false, status: 401 })
    await waitFor(() => expect(screen.getByText(/Welcome back/i)).toBeTruthy())
    u1()

    // 2. AdminRoute: initializing, unauthenticated, non-admin, admin
    let resolveAdminMe
    vi.spyOn(authService, 'getMe').mockImplementation(
      () =>
        new Promise((res) => {
          resolveAdminMe = res
        }),
    )
    const { unmount: u2 } = render(
      <AuthProvider>
        <MemoryRouter initialEntries={['/admin']}>
          <Routes>
            <Route
              path="/admin"
              element={
                <AdminRoute>
                  <div>Secret Admin</div>
                </AdminRoute>
              }
            />
            <Route path="/login" element={<div>Login Redirect</div>} />
            <Route path="/dashboard" element={<div>Dashboard Redirect</div>} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>,
    )
    expect(document.querySelector('.step-spin-icon')).toBeTruthy()
    resolveAdminMe({ success: false, status: 401 })
    await waitFor(() => expect(screen.getByText('Login Redirect')).toBeTruthy())
    u2()

    // Non-admin -> /dashboard
    vi.spyOn(authService, 'getMe').mockResolvedValueOnce({
      success: true,
      user: { id: 'u1', email: 'u@x.com', role: 'user' },
    })
    const { unmount: u3 } = render(
      <AuthProvider>
        <MemoryRouter initialEntries={['/admin']}>
          <Routes>
            <Route
              path="/admin"
              element={
                <AdminRoute>
                  <div>Secret Admin</div>
                </AdminRoute>
              }
            />
            <Route path="/dashboard" element={<div>Dashboard Redirect</div>} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>,
    )
    await waitFor(() => expect(screen.getByText('Dashboard Redirect')).toBeTruthy())
    u3()

    // Admin -> renders children
    vi.spyOn(authService, 'getMe').mockResolvedValueOnce({
      success: true,
      user: { id: 'a1', email: 'a@x.com', role: 'admin' },
    })
    render(
      <AuthProvider>
        <MemoryRouter initialEntries={['/admin']}>
          <Routes>
            <Route
              path="/admin"
              element={
                <AdminRoute>
                  <div>Secret Admin</div>
                </AdminRoute>
              }
            />
          </Routes>
        </MemoryRouter>
      </AuthProvider>,
    )
    await waitFor(() => expect(screen.getByText('Secret Admin')).toBeTruthy())

    // 3. Authenticated user on /login -> PublicAuthRoute redirects to /dashboard -> ProtectedRoute renders Dashboard
    vi.spyOn(authService, 'getCurrentUser').mockReturnValue({
      id: 'u1',
      email: 'u@x.com',
      role: 'user',
    })
    vi.spyOn(authService, 'getMe').mockResolvedValue({
      success: true,
      user: { id: 'u1', email: 'u@x.com', role: 'user' },
    })
    window.history.pushState({}, '', '/login')
    const { unmount: u4 } = render(<App />)
    await waitFor(() => expect(screen.getByText(/Good to see you/i)).toBeTruthy())
    u4()
  })

  it('main.jsx mounts App into #root element', async () => {
    vi.spyOn(authService, 'getCurrentUser').mockReturnValue(null)
    vi.spyOn(authService, 'getMe').mockResolvedValue({ success: false, status: 401 })

    const rootEl = document.createElement('div')
    rootEl.id = 'root'
    document.body.appendChild(rootEl)

    window.history.pushState({}, '', '/login')
    await import('../main.jsx')

    await waitFor(() => expect(rootEl.innerHTML).not.toBe(''))
    rootEl.remove()
  })
})
