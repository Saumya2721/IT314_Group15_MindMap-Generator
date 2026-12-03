// @vitest-environment jsdom
import React, { StrictMode } from 'react'
import {
  act,
  cleanup,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AuthProvider, useAuth } from '../context/AuthContext'
import LoginPage from '../pages/LoginPage'
import OAuthCallbackPage from '../pages/OAuthCallbackPage'
import ResetPasswordPage from '../pages/ResetPasswordPage'
import { authService } from '../services/authService'

vi.mock('../services/authService', () => ({
  authService: {
    getCurrentUser: vi.fn(),
    getMe: vi.fn(),
    login: vi.fn(),
    register: vi.fn(),
    loginWithGoogle: vi.fn(),
    logout: vi.fn(),
    exchangeGoogleCode: vi.fn(),
    forgotPassword: vi.fn(),
    resetPassword: vi.fn(),
  },
}))

const member = { id: 'member-1', name: 'Ada', email: 'ada@example.org' }

beforeEach(() => {
  vi.resetAllMocks()
  authService.getCurrentUser.mockReturnValue(null)
  authService.getMe.mockResolvedValue({ success: false, status: 401 })
  sessionStorage.clear()
  window.history.replaceState({}, '', '/')
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

function renderAuthRoute(url, page) {
  return render(
    <AuthProvider>
      <MemoryRouter
        initialEntries={[url]}
        future={{ v7_startTransition: true, v7_relativeSplatPath: true }}
      >
        <Routes>
          <Route path={url.split('?')[0]} element={page} />
          {url.split('?')[0] !== '/login' && (
            <Route path="/login" element={<p>Sign-in destination</p>} />
          )}
          <Route path="/dashboard" element={<p>Dashboard destination</p>} />
          <Route path="/editor/map-1" element={<p>Editor destination</p>} />
        </Routes>
      </MemoryRouter>
    </AuthProvider>,
  )
}

function enter(field, value) {
  fireEvent.change(screen.getByPlaceholderText(field), { target: { value } })
}

describe('session state', () => {
  it('hydrates the cached user from the server and clears it on sign-out failure', async () => {
    authService.getCurrentUser.mockReturnValue({ name: 'Old profile' })
    authService.getMe.mockResolvedValue({ success: true, user: member })
    const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider })
    await waitFor(() => expect(result.current.isInitializing).toBe(false))
    expect(result.current.user).toEqual(member)
    authService.logout.mockRejectedValue(new Error('Network error'))
    await act(async () => {
      await expect(result.current.logout()).rejects.toThrow('Network error')
    })
    expect(result.current.user).toBeNull()
    expect(result.current.loading).toBe(false)
  })

  it('resets initialization after errors and supports Google sign-in and rehydration', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    authService.getMe.mockRejectedValueOnce(new Error('Offline'))
    const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider })
    await waitFor(() => expect(result.current.isInitializing).toBe(false))
    expect(result.current.user).toBeNull()
    authService.loginWithGoogle.mockResolvedValue({ success: true, user: member })
    await act(async () => result.current.loginWithGoogle())
    expect(result.current.user).toEqual(member)
    authService.getMe.mockRejectedValueOnce(new Error('Unavailable'))
    await act(async () => {
      expect(await result.current.hydrateFromOAuth()).toEqual({
        success: false,
        error: 'Session hydration failed after Google sign-in.',
      })
    })
  })
})

describe('login and registration', () => {
  it('validates sign-in, clears field warnings on edit and navigates after successful login', async () => {
    authService.login.mockResolvedValueOnce({ success: false, error: 'Incorrect credentials' })
    authService.login.mockResolvedValueOnce({ success: true, user: member })
    const { container } = renderAuthRoute('/login', <LoginPage />)
    const form = container.querySelector('form')
    fireEvent.submit(form)
    expect(await screen.findByText('Email address is required.')).toBeTruthy()
    expect(screen.getByText('Password is required.')).toBeTruthy()
    enter('name@institution.org', 'wrong')
    enter('Enter passphrase', 'short')
    fireEvent.submit(form)
    expect(screen.getByText('Please enter a valid email address.')).toBeTruthy()
    expect(screen.getByText('Password must be at least 6 characters.')).toBeTruthy()
    expect(authService.login).not.toHaveBeenCalled()
    enter('name@institution.org', member.email)
    enter('Enter passphrase', 'correct-test-password')
    fireEvent.click(screen.getByRole('button', { name: 'Show password' }))
    expect(screen.getByPlaceholderText('Enter passphrase').type).toBe('text')
    fireEvent.submit(form)
    expect(await screen.findByText('Incorrect credentials')).toBeTruthy()
    fireEvent.submit(form)
    expect(await screen.findByText('Dashboard destination')).toBeTruthy()
    expect(authService.login).toHaveBeenCalledWith(member.email, 'correct-test-password')
  })

  it('validates registration confirmation and returns the user to sign in after registration', async () => {
    authService.register.mockResolvedValue({ success: true, message: 'Check your email to verify' })
    const { container } = renderAuthRoute('/login', <LoginPage />)
    fireEvent.click(screen.getByRole('button', { name: 'Sign up' }))
    const form = container.querySelector('form')
    fireEvent.submit(form)
    expect(screen.getByText('Full name is required.')).toBeTruthy()
    expect(screen.getByText('Confirm your password.')).toBeTruthy()
    enter('Ada Lovelace', 'Ada')
    enter('name@institution.org', member.email)
    enter('Create secure password', 'correct-test-password')
    enter('Repeat password', 'different-test-password')
    fireEvent.submit(form)
    expect(screen.getByText('Passwords do not match.')).toBeTruthy()
    expect(authService.register).not.toHaveBeenCalled()
    enter('Repeat password', 'correct-test-password')
    fireEvent.submit(form)
    expect(await screen.findByText('Check your email to verify')).toBeTruthy()
    expect(authService.register).toHaveBeenCalledWith('Ada', member.email, 'correct-test-password')
    expect(screen.getByPlaceholderText('Enter passphrase')).toBeTruthy()
  })

  it('requires an email before requesting recovery and shows the service response', async () => {
    authService.forgotPassword.mockResolvedValue({ success: true, message: 'Instructions sent' })
    renderAuthRoute('/login', <LoginPage />)
    const forgot = screen.getByText('Forgot password?')
    fireEvent.click(forgot)
    expect(screen.getByText(/Enter your email address above/)).toBeTruthy()
    expect(authService.forgotPassword).not.toHaveBeenCalled()
    enter('name@institution.org', member.email)
    fireEvent.click(forgot)
    expect(await screen.findByText('Instructions sent')).toBeTruthy()
    expect(authService.forgotPassword).toHaveBeenCalledWith(member.email)
  })
})

describe('Google callback and password recovery', () => {
  it.each([
    ['/auth/callback', /No authorization code received/],
    ['/auth/callback?error=access_denied&error_description=User%20denied', /User denied/],
  ])('shows a usable sign-in error for %s', async (url, text) => {
    renderAuthRoute(url, <OAuthCallbackPage />)
    expect(await screen.findByText(text)).toBeTruthy()
    expect(authService.exchangeGoogleCode).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Back to sign in' }))
    expect(await screen.findByText('Sign-in destination')).toBeTruthy()
  })

  it.each([
    ['/editor/map-1', 'Editor destination'],
    ['//example.org', 'Dashboard destination'],
  ])(
    'exchanges authorization once and validates the saved destination',
    async (path, destination) => {
      sessionStorage.setItem('mindweave_oauth_return_to', path)
      authService.exchangeGoogleCode.mockResolvedValue({ success: true })
      authService.getMe.mockResolvedValue({ success: true, user: member })
      renderAuthRoute(
        '/auth/callback?code=test-code',
        <StrictMode>
          <OAuthCallbackPage />
        </StrictMode>,
      )
      expect(await screen.findByText(destination)).toBeTruthy()
      expect(authService.exchangeGoogleCode).toHaveBeenCalledExactlyOnceWith('test-code')
      expect(sessionStorage.getItem('mindweave_oauth_return_to')).toBeNull()
    },
  )

  it.each([
    [false, /Google sign-in failed/],
    [true, /Session could not be confirmed/],
  ])(
    'shows callback errors during code exchange or session confirmation',
    async (exchange, error) => {
      authService.exchangeGoogleCode.mockResolvedValue({ success: exchange })
      renderAuthRoute('/auth/callback?code=test-code', <OAuthCallbackPage />)
      expect(await screen.findByText(error)).toBeTruthy()
      expect(screen.getByText('Google Sign-In Failed')).toBeTruthy()
    },
  )

  it('exchanges a PKCE recovery code, validates the new password and redirects after saving', async () => {
    vi.useFakeTimers()
    authService.exchangeGoogleCode.mockResolvedValue({ success: true, token: 'recovery-token' })
    authService.resetPassword.mockResolvedValue({ success: true })
    const { container } = renderAuthRoute(
      '/reset-password?code=recovery-code',
      <ResetPasswordPage />,
    )
    await act(async () => {})
    const form = container.querySelector('form')
    fireEvent.submit(form)
    expect(screen.getByText('Please enter a new password.')).toBeTruthy()
    enter('Enter new passphrase (min. 6 characters)', 'short')
    fireEvent.submit(form)
    expect(screen.getByText('Password must be at least 6 characters.')).toBeTruthy()
    enter('Enter new passphrase (min. 6 characters)', 'new-test-password')
    enter('Confirm new passphrase', 'different-password')
    fireEvent.submit(form)
    expect(screen.getByText('Passwords do not match.')).toBeTruthy()
    enter('Confirm new passphrase', 'new-test-password')
    await act(async () => fireEvent.submit(form))
    expect(authService.exchangeGoogleCode).toHaveBeenCalledWith('recovery-code')
    expect(authService.resetPassword).toHaveBeenCalledExactlyOnceWith(
      'recovery-token',
      'new-test-password',
    )
    expect(screen.getByText(/successfully reset/)).toBeTruthy()
    await act(async () => vi.advanceTimersByTimeAsync(2000))
    expect(screen.getByText('Sign-in destination')).toBeTruthy()
  })

  it('disables the reset form when a recovery link has no token', async () => {
    const { container } = renderAuthRoute('/reset-password', <ResetPasswordPage />)
    expect(await screen.findByText(/No recovery token found/)).toBeTruthy()
    expect(container.querySelector('button[type="submit"]').disabled).toBe(true)
    expect(authService.resetPassword).not.toHaveBeenCalled()
  })
})
