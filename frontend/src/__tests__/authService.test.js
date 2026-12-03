import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  apiClient,
  clearStoredAuth,
  getStoredToken,
  getStoredUser,
  setStoredToken,
  setStoredUser,
} from '../services/apiClient'
import { authService } from '../services/authService'

vi.mock('../services/apiClient', () => ({
  apiClient: { get: vi.fn(), post: vi.fn() },
  clearStoredAuth: vi.fn(),
  getStoredToken: vi.fn(),
  getStoredUser: vi.fn(),
  setStoredToken: vi.fn(),
  setStoredUser: vi.fn(),
}))

const user = { id: 'user-1', email: 'ada@example.org', name: 'Ada', role: 'user' }
const session = { user, access_token: 'test-token' }

beforeEach(() => vi.resetAllMocks())
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('authentication with the API', () => {
  it('stores a successful login and forwards the remember setting', async () => {
    apiClient.post.mockResolvedValue({ ok: true, data: session })
    const result = await authService.login(user.email, 'test-password', false)
    expect(apiClient.post).toHaveBeenCalledWith('/auth/login', {
      email: user.email,
      password: 'test-password',
    })
    expect(result).toMatchObject({ success: true, token: session.access_token, user })
    expect(setStoredToken).toHaveBeenCalledWith(session.access_token, false)
    expect(setStoredUser).toHaveBeenCalledWith(result.user, false)
  })

  it('reports a login failure without persisting a session', async () => {
    apiClient.post.mockResolvedValue({ ok: false })
    expect(await authService.login(user.email, 'bad-password')).toEqual({
      success: false,
      error: 'Invalid email or password.',
    })
    expect(setStoredToken).not.toHaveBeenCalled()
    expect(setStoredUser).not.toHaveBeenCalled()
  })

  it.each([
    [true, /check your email/],
    [false, /please log in/i],
  ])('reports whether registration requires confirmation', async (required, message) => {
    apiClient.post.mockResolvedValue({
      ok: true,
      data: { user, email_confirmation_required: required },
    })
    expect(await authService.register(' Ada ', user.email, 'test-password')).toMatchObject({
      success: true,
      emailConfirmationRequired: required,
      message: expect.stringMatching(message),
      user,
    })
    expect(apiClient.post).toHaveBeenCalledWith('/auth/signup', {
      name: 'Ada',
      email: user.email,
      password: 'test-password',
    })
  })

  it('retains a server registration error', async () => {
    apiClient.post.mockResolvedValue({ ok: false, error: 'Already registered' })
    expect(await authService.register('Ada', user.email, 'test-password')).toEqual({
      success: false,
      error: 'Already registered',
    })
  })

  it('clears the session even if the sign-out request fails', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    apiClient.post.mockRejectedValue(new Error('Offline'))
    expect(await authService.logout()).toEqual({ success: true })
    expect(apiClient.post).toHaveBeenCalledWith('/auth/logout')
    expect(clearStoredAuth).toHaveBeenCalledOnce()
  })

  it('uses the profile details returned by /me to update the session', async () => {
    apiClient.get.mockResolvedValue({
      ok: true,
      data: { id: user.id, email: user.email, profile: { name: user.name, role: user.role } },
    })
    const result = await authService.getMe()
    expect(result).toMatchObject({ success: true, user })
    expect(setStoredUser).toHaveBeenCalledWith(result.user)
  })

  it.each([
    [401, true],
    [503, false],
  ])('clears cached authentication only if /me returns 401', async (status, clear) => {
    apiClient.get.mockResolvedValue({ ok: false, status, error: 'Unable to load profile' })
    expect(await authService.getMe()).toEqual({
      success: false,
      status,
      error: 'Unable to load profile',
    })
    expect(clearStoredAuth).toHaveBeenCalledTimes(clear ? 1 : 0)
  })
})

describe('Google authorization', () => {
  const storageKey = 'mindweave_oauth_code_verifier'
  const googleUrl = 'https://accounts.google.com/authorize'

  it('preserves the verifier before redirecting to the authorization URL', async () => {
    const storage = { setItem: vi.fn() }
    const location = { href: '' }
    vi.stubGlobal('sessionStorage', storage)
    vi.stubGlobal('window', { location })
    apiClient.get.mockResolvedValue({
      ok: true,
      data: { google_auth_url: googleUrl, code_verifier: 'verifier' },
    })
    expect(await authService.loginWithGoogle()).toEqual({ success: true })
    expect(storage.setItem).toHaveBeenCalledWith(storageKey, 'verifier')
    expect(location.href).toBe(googleUrl)
  })

  it('continues the redirect if browser storage is unavailable', async () => {
    const location = { href: '' }
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.stubGlobal('window', { location })
    vi.stubGlobal('sessionStorage', {
      setItem() {
        throw new Error('Storage unavailable')
      },
    })
    apiClient.get.mockResolvedValue({
      ok: true,
      data: { google_auth_url: googleUrl, code_verifier: 'verifier' },
    })
    expect(await authService.loginWithGoogle()).toEqual({ success: true })
    expect(location.href).toBe(googleUrl)
  })

  it('reports an unavailable authorization service', async () => {
    apiClient.get.mockResolvedValue({ ok: false })
    expect(await authService.loginWithGoogle()).toMatchObject({
      success: false,
      error: expect.stringMatching(/unavailable/i),
    })
  })

  it('exchanges the code with the one-time verifier and saves the session', async () => {
    const storage = { getItem: vi.fn(() => 'verifier'), removeItem: vi.fn() }
    vi.stubGlobal('sessionStorage', storage)
    apiClient.post.mockResolvedValue({ ok: true, data: session })
    expect(await authService.exchangeGoogleCode('oauth-code')).toMatchObject({
      success: true,
      user,
      token: session.access_token,
    })
    expect(storage.removeItem).toHaveBeenCalledWith(storageKey)
    expect(apiClient.post).toHaveBeenCalledWith('/auth/google/callback', {
      code: 'oauth-code',
      code_verifier: 'verifier',
    })
    expect(setStoredToken).toHaveBeenCalledWith(session.access_token, true)
  })

  it('reports exchange errors even when the verifier cannot be read', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.stubGlobal('sessionStorage', {
      getItem() {
        throw new Error('Storage unavailable')
      },
    })
    apiClient.post.mockResolvedValue({ ok: false })
    expect(await authService.exchangeGoogleCode('expired')).toMatchObject({
      success: false,
      error: expect.stringMatching(/expired/i),
    })
    expect(apiClient.post).toHaveBeenCalledWith('/auth/google/callback', { code: 'expired' })
    expect(setStoredToken).not.toHaveBeenCalled()
  })
})

describe('password reset and session access', () => {
  it('requests reset instructions for the supplied email', async () => {
    apiClient.post.mockResolvedValue({ ok: true })
    expect(await authService.forgotPassword(user.email)).toMatchObject({
      success: true,
      message: expect.stringMatching(/instructions sent/i),
    })
    expect(apiClient.post).toHaveBeenCalledWith('/auth/forgot-password', { email: user.email })
  })

  it.each([
    [true, /successfully reset/],
    [false, /may have expired/],
  ])('handles the password reset response (%s)', async (ok, feedback) => {
    apiClient.post.mockResolvedValue({ ok })
    const result = await authService.resetPassword('reset-token', 'new-test-password')
    expect(result.success).toBe(ok)
    expect(result.message ?? result.error).toMatch(feedback)
    expect(apiClient.post).toHaveBeenCalledWith(
      '/auth/reset-password',
      { new_password: 'new-test-password' },
      { headers: { Authorization: 'Bearer reset-token' } },
    )
  })

  it('reports a reset-instructions failure', async () => {
    apiClient.post.mockResolvedValue({ ok: false })
    expect(await authService.forgotPassword(user.email)).toEqual({
      success: false,
      error: 'Could not send password reset email.',
    })
  })

  it('exposes and clears stored session data', () => {
    getStoredUser.mockReturnValue(user)
    getStoredToken.mockReturnValue(session.access_token)
    expect(authService.getCurrentUser()).toBe(user)
    expect(authService.getAccessToken()).toBe(session.access_token)
    authService.clearSession()
    expect(clearStoredAuth).toHaveBeenCalledOnce()
  })
})
