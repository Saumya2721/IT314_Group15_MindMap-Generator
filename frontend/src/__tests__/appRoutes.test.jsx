// @vitest-environment jsdom
import React from 'react'
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../App'

const session = vi.hoisted(() => ({ user: null, isInitializing: false }))

vi.mock('../context/AuthContext', () => ({
  AuthProvider: ({ children }) => children,
  useAuth: () => session,
}))
vi.mock('../context/MindMapContext', () => ({ MindMapProvider: ({ children }) => children }))
vi.mock('../pages/LoginPage', () => ({ default: () => <p>Login destination</p> }))
vi.mock('../pages/ResetPasswordPage', () => ({ default: () => <p>Reset destination</p> }))
vi.mock('../pages/OAuthCallbackPage', () => ({ default: () => <p>Callback destination</p> }))
vi.mock('../pages/DashboardPage', () => ({ default: () => <p>Dashboard destination</p> }))
vi.mock('../pages/CreateMapPage', () => ({ default: () => <p>Create destination</p> }))
vi.mock('../pages/GeneratingPage', () => ({ default: () => <p>Generating destination</p> }))
vi.mock('../pages/EditorPage', () => ({ default: () => <p>Editor destination</p> }))
vi.mock('../pages/memory/MemoryPage', () => ({ default: () => <p>Memory destination</p> }))
vi.mock('../pages/admin/AdminPage', () => ({ default: () => <p>Admin destination</p> }))
vi.mock('../pages/admin/AdminPipelineConfigPage', () => ({
  default: () => <p>Config destination</p>,
}))

beforeEach(() => {
  session.user = null
  session.isInitializing = false
})
afterEach(() => {
  cleanup()
  window.history.replaceState({}, '', '/')
})

function open(path, state = {}) {
  window.history.replaceState(state, '', path)
  return render(<App />)
}

describe('application routing', () => {
  it('waits for authentication hydration before rendering protected private content', () => {
    session.isInitializing = true
    open('/editor/map-1')
    expect(screen.getByText(/Restoring cognitive workspace/)).toBeTruthy()
    expect(screen.queryByText('Editor destination')).toBeNull()
  })

  it('does not expose the admin screen while a session is loading', () => {
    session.isInitializing = true
    open('/admin')
    expect(screen.getByText('sync')).toBeTruthy()
    expect(screen.queryByText('Admin destination')).toBeNull()
  })

  it('keeps the sign-in screen hidden while restoring the session', () => {
    session.isInitializing = true
    const { container } = open('/login')
    expect(container.innerHTML).toBe('')
  })

  it.each([
    '/dashboard',
    '/create',
    '/generating',
    '/editor/map-1',
    '/memory',
    '/admin',
    '/admin/config',
  ])('redirects an anonymous user to sign-in from %s', async (path) => {
    open(path)
    expect(await screen.findByText('Login destination')).toBeTruthy()
    expect(window.location.pathname).toBe('/login')
    expect(window.history.state.usr.from.pathname).toBe(path)
  })

  it.each([
    ['/', 'Dashboard destination'],
    ['/not-a-route', 'Dashboard destination'],
    ['/login', 'Dashboard destination'],
    ['/create', 'Create destination'],
    ['/generating', 'Generating destination'],
    ['/editor/map-1', 'Editor destination'],
    ['/memory', 'Memory destination'],
    ['/admin', 'Dashboard destination'],
  ])('renders the permitted destination for a signed-in member at %s', async (path, label) => {
    session.user = { id: 'member', role: 'user' }
    open(path)
    expect(await screen.findByText(label)).toBeTruthy()
  })

  it('forwards a restored session to the page they originally requested', async () => {
    session.user = { id: 'member', role: 'user' }
    open('/login', { usr: { from: { pathname: '/editor/map-1' } } })
    expect(await screen.findByText('Editor destination')).toBeTruthy()
  })

  it.each([
    ['/admin', 'Admin destination'],
    ['/admin/config', 'Config destination'],
  ])('renders %s for an administrator', async (path, label) => {
    session.user = { id: 'admin', role: 'admin' }
    open(path)
    expect(await screen.findByText(label)).toBeTruthy()
  })

  it.each([
    ['/reset-password?code=recovery-code', 'Reset destination'],
    ['/auth/callback?code=login-code', 'Callback destination'],
  ])('permits the public authentication callback at %s', async (path, label) => {
    open(path)
    expect(await screen.findByText(label)).toBeTruthy()
  })
})
