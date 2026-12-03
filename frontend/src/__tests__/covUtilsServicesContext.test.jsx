// @vitest-environment jsdom
import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, waitFor, cleanup } from '@testing-library/react'

import { formatRelativeTime, getUserAvatar } from '../utils/formatters'
import { transformBackendGraph } from '../utils/layout'
import { validateConnection } from '../utils/connectionGuards'
import { validateFile, validateSeedUrl } from '../utils/uploadValidation'
import { adminService } from '../services/adminService'
import { apiClient, formatApiError, clearStoredAuth } from '../services/apiClient'
import { authService } from '../services/authService'
import { mindMapService } from '../services/mindMapService'
import {
  exportMindMap,
  extractPathBounds,
  prepareClonedCanvasForExport,
} from '../services/exportService'
import { AuthProvider, useAuth } from '../context/AuthContext'
import { MindMapProvider, useMindMap } from '../context/MindMapContext'

// Mock dynamic imports used by exportService.exportMindMap
const mockPdfSave = vi.fn()
const mockPdfAddImage = vi.fn()
const mockPdfSetFillColor = vi.fn()
const mockPdfRect = vi.fn()
const mockJsPDF = vi.fn().mockImplementation(function MockJsPDF() {
  this.setFillColor = mockPdfSetFillColor
  this.rect = mockPdfRect
  this.addImage = mockPdfAddImage
  this.save = mockPdfSave
})

const mockHtml2Canvas = vi.fn()

vi.mock('html2canvas', () => ({
  default: (...args) => mockHtml2Canvas(...args),
}))

vi.mock('jspdf', () => ({
  default: function (...args) {
    return new mockJsPDF(...args)
  },
}))

beforeEach(() => {
  const storage = new Map()
  vi.stubGlobal('localStorage', {
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, String(value)),
    removeItem: (key) => storage.delete(key),
    clear: () => storage.clear(),
  })
})

afterEach(() => vi.unstubAllGlobals())

describe('Coverage: utils (formatters, layout, connectionGuards, uploadValidation)', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('formatRelativeTime covers all time buckets and error fallbacks', () => {
    expect(formatRelativeTime('')).toBe('Recently')
    expect(formatRelativeTime(null)).toBe('Recently')
    expect(formatRelativeTime('not-a-date')).toBe('not-a-date')

    vi.useFakeTimers()
    const base = new Date('2026-06-15T12:00:00Z')
    vi.setSystemTime(base)

    expect(formatRelativeTime(new Date(base.getTime() - 20 * 1000).toISOString())).toBe('Just now')
    expect(formatRelativeTime(new Date(base.getTime() - 5 * 60 * 1000).toISOString())).toBe(
      '5m ago',
    )
    expect(formatRelativeTime(new Date(base.getTime() - 3 * 3600 * 1000).toISOString())).toBe(
      '3h ago',
    )
    expect(formatRelativeTime(new Date(base.getTime() - 26 * 3600 * 1000).toISOString())).toBe(
      'Yesterday',
    )
    expect(formatRelativeTime(new Date(base.getTime() - 4 * 86400 * 1000).toISOString())).toBe(
      '4d ago',
    )

    const sameYear = formatRelativeTime('2026-01-10T12:00:00Z')
    expect(sameYear).toMatch(/Jan/)

    const prevYear = formatRelativeTime('2024-03-05T12:00:00Z')
    expect(prevYear).toMatch(/2024/)

    // Trigger catch block via getter throwing inside try
    const evilDate = {
      toString() {
        throw new Error('boom')
      },
      valueOf() {
        throw new Error('boom')
      },
    }
    expect(formatRelativeTime(evilDate)).toBe('Recently')
  })

  it('getUserAvatar returns custom avatar or falls back to ui-avatars', () => {
    expect(getUserAvatar({ avatar: 'https://cdn.example.com/a.png' })).toBe(
      'https://cdn.example.com/a.png',
    )
    expect(getUserAvatar({ name: 'Ada Lovelace' })).toContain('Ada%20Lovelace')
    expect(getUserAvatar({ email: 'grace@example.com' })).toContain('grace')
    expect(getUserAvatar({})).toContain('User')
  })

  it('transformBackendGraph handles empty, zero-coord auto-layout, and explicit coords', () => {
    expect(transformBackendGraph([], [])).toEqual([])
    expect(transformBackendGraph(null, null)).toEqual([])

    const rawNodes = [
      { id: '1', label: 'Root', node_type: 'root', pos_x: 0, pos_y: 0 },
      {
        id: '2',
        label: 'Branch 1',
        node_type: 'branch',
        pos_x: 0,
        pos_y: 0,
        background_color: '#111111',
      },
      {
        id: '3',
        label: 'Leaf 1',
        node_type: 'concept',
        pos_x: 0,
        pos_y: 0,
        node_data: { category: 'Detail' },
      },
      { id: '4', pos_x: 0, pos_y: 0 },
    ]
    const rawEdges = [
      { source_node_id: '1', target_node_id: '2' },
      { source: '2', target: '3' },
      { source: null, target: '4' },
    ]

    const autoLayout = transformBackendGraph(rawNodes, rawEdges)
    expect(autoLayout).toHaveLength(4)
    expect(autoLayout[0]).toMatchObject({ id: '1', type: 'core', x: 80, y: 280 })
    expect(autoLayout[1]).toMatchObject({ id: '2', type: 'branch', x: 480, tint: '#111111' })
    expect(autoLayout[2]).toMatchObject({ id: '3', type: 'leaf', x: 860, category: 'Detail' })
    expect(autoLayout[3]).toMatchObject({ id: '4', title: 'Untitled Concept', parentId: '1' })

    // Fallback root detection when no node_type === 'root' and explicit non-zero coords
    const noRootExplicit = transformBackendGraph(
      [
        { id: 'a', label: 'A', pos_x: 100, pos_y: 200 },
        { id: 'b', label: 'B', pos_x: 300, pos_y: 400 },
      ],
      [{ source_node_id: 'a', target_node_id: 'b' }],
    )
    expect(noRootExplicit[0].type).toBe('core')
    expect(noRootExplicit[0].x).toBe(100)
    expect(noRootExplicit[1].type).toBe('branch')

    // Cycle where every node has a parent in parentLookup -> falls back to rawNodes[0]
    const cyclic = transformBackendGraph(
      [
        { id: 'x', label: 'X', pos_x: 10, pos_y: 10 },
        { id: 'y', label: 'Y', pos_x: 20, pos_y: 20 },
      ],
      [
        { source_node_id: 'y', target_node_id: 'x' },
        { source_node_id: 'x', target_node_id: 'y' },
      ],
    )
    expect(cyclic[0].type).toBe('core')
  })

  it('connectionGuards.validateConnection rejects missing endpoints and uploadValidation edge cases', () => {
    expect(validateConnection([], [], {})).toEqual({
      valid: false,
      reason: 'Invalid connection endpoints.',
    })
    expect(validateFile(null)).toEqual({ isValid: false, error: 'Invalid file object.' })
    expect(validateFile('bad')).toEqual({ isValid: false, error: 'Invalid file object.' })
    expect(validateSeedUrl('https://localhost.')).toEqual({
      isValid: false,
      error: 'Invalid URL format. Hostname must be a valid public domain.',
    })
    expect(validateSeedUrl('https://intranet')).toEqual({
      isValid: false,
      error: 'Invalid URL format. Hostname must be a valid public domain.',
    })
  })
})

describe('Coverage: services (adminService, apiClient, authService, mindMapService, exportService)', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    clearStoredAuth()
    sessionStorage.clear()
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('adminService.deleteUser and apiClient.formatApiError fallback', async () => {
    const delSpy = vi
      .spyOn(apiClient, 'delete')
      .mockResolvedValueOnce({ ok: true, data: { deleted: true } })
      .mockResolvedValueOnce({ ok: false, error: 'Delete failed' })

    expect(await adminService.deleteUser('u/1')).toEqual({ deleted: true })
    expect(delSpy).toHaveBeenCalledWith('/api/admin/users/u%2F1')
    await expect(adminService.deleteUser('u/1')).rejects.toThrow('Delete failed')

    expect(formatApiError({ unrelated: true }, 'Fallback msg')).toBe('Fallback msg')
  })

  it('authService covers all login, register, logout, getMe, OAuth, and password reset paths', async () => {
    // login fail & success
    vi.spyOn(apiClient, 'post').mockResolvedValueOnce({ ok: false, error: 'Bad creds' })
    expect(await authService.login('a@b.com', 'pw')).toEqual({
      success: false,
      error: 'Bad creds',
    })

    vi.spyOn(apiClient, 'post').mockResolvedValueOnce({
      ok: true,
      data: {
        access_token: 'tok-1',
        user: { id: 'u1', email: 'a@b.com', name: 'Alice', role: 'admin' },
      },
    })
    const loginOk = await authService.login('a@b.com', 'pw')
    expect(loginOk.success).toBe(true)
    expect(loginOk.token).toBe('tok-1')
    expect(authService.getAccessToken()).toBe('tok-1')
    expect(authService.getCurrentUser()?.email).toBe('a@b.com')

    // login without token / user fallback
    vi.spyOn(apiClient, 'post').mockResolvedValueOnce({ ok: true, data: {} })
    const loginMin = await authService.login('min@b.com', 'pw')
    expect(loginMin.success).toBe(true)
    expect(loginMin.user.name).toBe('Curator')

    // register fail & success (emailConfirmationRequired true & false)
    vi.spyOn(apiClient, 'post').mockResolvedValueOnce({ ok: false })
    expect(await authService.register('', 'a@b.com', 'pw')).toEqual({
      success: false,
      error: 'Registration failed. Please try again.',
    })
    vi.spyOn(apiClient, 'post').mockResolvedValueOnce({
      ok: true,
      data: { email_confirmation_required: true },
    })
    expect((await authService.register(' Bob ', 'b@b.com', 'pw')).message).toContain(
      'check your email',
    )
    vi.spyOn(apiClient, 'post').mockResolvedValueOnce({
      ok: true,
      data: { email_confirmation_required: false },
    })
    expect((await authService.register(null, 'b@b.com', 'pw')).message).toContain('Please log in')

    // logout normal + throwing
    vi.spyOn(apiClient, 'post').mockResolvedValueOnce({ ok: true })
    expect(await authService.logout()).toEqual({ success: true })
    expect(authService.getAccessToken()).toBeNull()

    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.spyOn(apiClient, 'post').mockRejectedValueOnce(new Error('net'))
    expect(await authService.logout()).toEqual({ success: true })
    expect(warnSpy).toHaveBeenCalled()

    // getMe 401, non-401, success
    vi.spyOn(apiClient, 'get').mockResolvedValueOnce({ ok: false, status: 401, error: 'Unauth' })
    expect(await authService.getMe()).toEqual({ success: false, status: 401, error: 'Unauth' })

    vi.spyOn(apiClient, 'get').mockResolvedValueOnce({ ok: false, status: 500, error: 'Err' })
    expect(await authService.getMe()).toEqual({ success: false, status: 500, error: 'Err' })

    vi.spyOn(apiClient, 'get').mockResolvedValueOnce({
      ok: true,
      data: { id: 'u2', email: 'c@d.com', profile: { name: 'Carol', role: 'user' } },
    })
    const meOk = await authService.getMe()
    expect(meOk.success).toBe(true)
    expect(meOk.user.name).toBe('Carol')

    // loginWithGoogle fail & success (with window.location mock)
    vi.spyOn(apiClient, 'get').mockResolvedValueOnce({ ok: false })
    expect(await authService.loginWithGoogle()).toEqual({
      success: false,
      error: 'Google authentication service is currently unavailable.',
    })

    const origLoc = window.location
    delete window.location
    window.location = { href: '' }
    vi.spyOn(apiClient, 'get').mockResolvedValueOnce({
      ok: true,
      data: { google_auth_url: 'https://accounts.google.com/o/oauth2', code_verifier: 'ver-123' },
    })
    expect(await authService.loginWithGoogle()).toEqual({ success: true })
    expect(sessionStorage.getItem('mindweave_oauth_code_verifier')).toBe('ver-123')
    expect(window.location.href).toBe('https://accounts.google.com/o/oauth2')

    // loginWithGoogle when sessionStorage.setItem throws
    vi.spyOn(Storage.prototype, 'setItem').mockImplementationOnce(() => {
      throw new Error('quota')
    })
    vi.spyOn(apiClient, 'get').mockResolvedValueOnce({
      ok: true,
      data: { google_auth_url: 'https://accounts.google.com/o/oauth2', code_verifier: 'ver-456' },
    })
    expect(await authService.loginWithGoogle()).toEqual({ success: true })
    window.location = origLoc

    // exchangeGoogleCode fail & success
    vi.spyOn(apiClient, 'post').mockResolvedValueOnce({ ok: false })
    expect(await authService.exchangeGoogleCode('code-1')).toEqual({
      success: false,
      error: 'Google sign-in failed. The authorization code may have expired.',
    })

    sessionStorage.setItem('mindweave_oauth_code_verifier', 'ver-xyz')
    vi.spyOn(apiClient, 'post').mockResolvedValueOnce({
      ok: true,
      data: { access_token: 'gtok', user: { id: 'u3', email: 'g@d.com' } },
    })
    const exOk = await authService.exchangeGoogleCode('code-2')
    expect(exOk.success).toBe(true)
    expect(exOk.token).toBe('gtok')

    // exchangeGoogleCode when sessionStorage.getItem throws
    vi.spyOn(Storage.prototype, 'getItem').mockImplementationOnce(() => {
      throw new Error('blocked')
    })
    vi.spyOn(apiClient, 'post').mockResolvedValueOnce({ ok: true, data: {} })
    expect((await authService.exchangeGoogleCode('code-3')).success).toBe(true)

    // forgotPassword & resetPassword
    vi.spyOn(apiClient, 'post').mockResolvedValueOnce({ ok: false })
    expect((await authService.forgotPassword('a@b.com')).success).toBe(false)
    vi.spyOn(apiClient, 'post').mockResolvedValueOnce({ ok: true, data: {} })
    expect((await authService.forgotPassword('a@b.com')).success).toBe(true)

    vi.spyOn(apiClient, 'post').mockResolvedValueOnce({ ok: false })
    expect((await authService.resetPassword('rtok', 'newpw')).success).toBe(false)
    vi.spyOn(apiClient, 'post').mockResolvedValueOnce({ ok: true, data: {} })
    expect((await authService.resetPassword('rtok', 'newpw')).success).toBe(true)

    authService.clearSession()
    expect(authService.getAccessToken()).toBeNull()
  })

  it('mindMapService covers all endpoints and error throws', async () => {
    const getSpy = vi.spyOn(apiClient, 'get')
    const postSpy = vi.spyOn(apiClient, 'post')
    const patchSpy = vi.spyOn(apiClient, 'patch')
    const delSpy = vi.spyOn(apiClient, 'delete')

    // getMaps
    getSpy.mockResolvedValueOnce({ ok: true, data: [{ id: 'm1', updated_at: '2026-01-01' }] })
    const maps = await mindMapService.getMaps({ limit: 10, offset: 5, sort: 'title' })
    expect(maps).toHaveLength(1)
    expect(getSpy).toHaveBeenCalledWith('/api/maps?limit=10&offset=5&sort=title')
    getSpy.mockResolvedValueOnce({ ok: false, error: 'getMaps err' })
    await expect(mindMapService.getMaps()).rejects.toThrow('getMaps err')

    // searchMaps
    getSpy.mockResolvedValueOnce({ ok: true, data: [{ id: 'm2', created_at: '2026-01-01' }] })
    expect(await mindMapService.searchMaps(' test ')).toHaveLength(1)
    getSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.searchMaps('')).rejects.toThrow('Failed to search mind maps')

    // getMapById
    getSpy.mockResolvedValueOnce({ ok: true, data: { id: 'm1', created_at: '2026-01-01' } })
    expect((await mindMapService.getMapById('m1')).id).toBe('m1')
    getSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.getMapById('m1')).rejects.toThrow('Map m1 not found')

    // createMap
    postSpy.mockResolvedValueOnce({ ok: true, data: { id: 'm3', title: 'New' } })
    expect((await mindMapService.createMap({ title: ' New ' })).lastEdited).toBe('Just now')
    postSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.createMap({})).rejects.toThrow('Failed to create mind map')

    // updateMap
    patchSpy.mockResolvedValueOnce({ ok: true, data: { id: 'm1', title: 'Upd' } })
    await mindMapService.updateMap('m1', {
      title: ' Upd ',
      is_public: true,
      view_x: 1,
      view_y: 2,
      view_zoom: 1.5,
    })
    patchSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.updateMap('m1', {})).rejects.toThrow('Failed to update mind map')

    // deleteMap
    delSpy.mockResolvedValueOnce({ ok: true, data: { ok: true } })
    expect(await mindMapService.deleteMap('m1')).toEqual({ ok: true })
    delSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.deleteMap('m1')).rejects.toThrow('Failed to delete mind map')

    // generateMap
    const file = new File(['hello'], 'notes.txt', { type: 'text/plain' })
    postSpy.mockResolvedValueOnce({ ok: true, data: { job_id: 'j1' } })
    expect(
      await mindMapService.generateMap('m1', {
        topic: ' Topic ',
        ideas: ' Ideas ',
        seedUrl: 'https://example.com',
        files: [file, 'not-a-file'],
      }),
    ).toEqual({ job_id: 'j1' })
    postSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.generateMap('m1', {})).rejects.toThrow(
      'Failed to initiate map generation',
    )

    // pollJobStatus, cancelJob, getLatestJob
    getSpy.mockResolvedValueOnce({ ok: true, data: { status: 'running' } })
    expect(await mindMapService.pollJobStatus('m1', 'j1')).toEqual({ status: 'running' })
    getSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.pollJobStatus('m1', 'j1')).rejects.toThrow(
      'Failed to check job progress',
    )

    postSpy.mockResolvedValueOnce({ ok: true, data: { status: 'cancelled' } })
    expect(await mindMapService.cancelJob('m1', 'j1', { deleteEmptyDraft: true })).toEqual({
      status: 'cancelled',
    })
    postSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.cancelJob('m1', 'j1')).rejects.toThrow(
      'Failed to cancel generation job',
    )

    getSpy.mockResolvedValueOnce({ ok: true, data: { job: { id: 'j1' } } })
    expect(await mindMapService.getLatestJob('m1')).toEqual({ id: 'j1' })
    getSpy.mockResolvedValueOnce({ ok: true, data: {} })
    expect(await mindMapService.getLatestJob('m1')).toBeNull()
    getSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.getLatestJob('m1')).rejects.toThrow('Failed to query latest job')

    // getMapGraph, updateMapGraph
    getSpy.mockResolvedValueOnce({ ok: true, data: { nodes: [], edges: [] } })
    expect(await mindMapService.getMapGraph('m1')).toEqual({ nodes: [], edges: [] })
    getSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.getMapGraph('m1')).rejects.toThrow('Failed to load mind map graph')

    patchSpy.mockResolvedValueOnce({ ok: true, data: { version: 2 } })
    expect(
      await mindMapService.updateMapGraph('m1', { nodes: [], edges: [], expected_version: 1 }),
    ).toEqual({ version: 2 })
    patchSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.updateMapGraph('m1', { nodes: [], edges: [] })).rejects.toThrow(
      'Failed to update mind map graph',
    )

    // regenerateMap, regenerateBranch
    postSpy.mockResolvedValueOnce({ ok: true, data: { job_id: 'j2' } })
    expect(await mindMapService.regenerateMap('m1', { instruction: ' expand ' })).toEqual({
      job_id: 'j2',
    })
    postSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.regenerateMap('m1', { instruction: 'x' })).rejects.toThrow(
      'Failed to initiate map regeneration',
    )

    postSpy.mockResolvedValueOnce({ ok: true, data: { job_id: 'j3' } })
    expect(
      await mindMapService.regenerateBranch('m1', 'n1', {
        instruction: ' detail ',
        detail_level: 'deep',
      }),
    ).toEqual({ job_id: 'j3' })
    postSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.regenerateBranch('m1', 'n1')).rejects.toThrow(
      'Failed to initiate branch regeneration',
    )

    // comments
    getSpy.mockResolvedValueOnce({ ok: true, data: [] })
    expect(await mindMapService.getNodeComments('m1', 'n1')).toEqual([])
    getSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.getNodeComments('m1', 'n1')).rejects.toThrow(
      'Failed to fetch node comments',
    )

    postSpy.mockResolvedValueOnce({ ok: true, data: { id: 'c1' } })
    expect(await mindMapService.createNodeComment('m1', 'n1', ' hi ')).toEqual({ id: 'c1' })
    postSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.createNodeComment('m1', 'n1', 'hi')).rejects.toThrow(
      'Failed to create comment',
    )

    patchSpy.mockResolvedValueOnce({ ok: true, data: { id: 'c1', status: 'resolved' } })
    await mindMapService.updateNodeComment('m1', 'n1', 'c1', { content: ' upd ', resolved: true })
    patchSpy.mockResolvedValueOnce({ ok: true, data: { id: 'c1', status: 'open' } })
    await mindMapService.updateNodeComment('m1', 'n1', 'c1', { status: 'open' })
    patchSpy.mockResolvedValueOnce({ ok: true, data: { id: 'c1', status: 'open' } })
    await mindMapService.updateNodeComment('m1', 'n1', 'c1', { resolved: false })
    patchSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.updateNodeComment('m1', 'n1', 'c1', {})).rejects.toThrow(
      'Failed to update comment',
    )

    delSpy.mockResolvedValueOnce({ ok: true, data: { deleted: true } })
    expect(await mindMapService.deleteNodeComment('m1', 'n1', 'c1')).toEqual({ deleted: true })
    delSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.deleteNodeComment('m1', 'n1', 'c1')).rejects.toThrow(
      'Failed to delete comment',
    )

    // chat history
    getSpy.mockResolvedValueOnce({ ok: true, data: [] })
    expect(await mindMapService.getChatHistory('m1')).toEqual([])
    getSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.getChatHistory('m1')).rejects.toThrow(
      'Failed to load conversation history',
    )

    // snapshots
    getSpy.mockResolvedValueOnce({
      ok: true,
      data: [{ id: 's1', map_id: 'm1', version_number: 2, trigger_source: 'manual' }],
    })
    const snaps = await mindMapService.getSnapshots('m1')
    expect(snaps[0].label).toBe('Version 2')
    getSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.getSnapshots('m1')).rejects.toThrow('Failed to fetch snapshots')

    getSpy.mockResolvedValueOnce({ ok: true, data: { id: 's1' } })
    expect((await mindMapService.getSnapshotDetail('m1', 's1')).snapshot_data).toEqual({
      nodes: [],
      edges: [],
    })
    getSpy.mockResolvedValueOnce({ ok: true, data: null })
    await expect(mindMapService.getSnapshotDetail('m1', 's1')).rejects.toThrow('Snapshot not found')
    getSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.getSnapshotDetail('m1', 's1')).rejects.toThrow(
      'Failed to fetch snapshot',
    )

    postSpy.mockResolvedValueOnce({ ok: true, data: { snapshot_id: 's1' } })
    expect(await mindMapService.restoreSnapshot('m1', 's1')).toEqual({ snapshot_id: 's1' })
    postSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.restoreSnapshot('m1', 's1')).rejects.toThrow(
      'Failed to restore snapshot',
    )

    delSpy.mockResolvedValueOnce({ ok: true, data: { ok: true } })
    expect(await mindMapService.deleteSnapshot('m1', 's1')).toEqual({ ok: true })
    delSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.deleteSnapshot('m1', 's1')).rejects.toThrow(
      'Failed to delete snapshot',
    )

    // sendChatMessage & confirmProposedAction
    postSpy.mockResolvedValueOnce({ ok: true, data: { id: 'msg1' } })
    expect(await mindMapService.sendChatMessage('m1', 'hello', null, 'n1')).toEqual({ id: 'msg1' })
    postSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.sendChatMessage('m1', 'hello')).rejects.toThrow(
      'Failed to send message',
    )

    postSpy.mockResolvedValueOnce({ ok: true, data: { confirmed: true } })
    expect(await mindMapService.confirmProposedAction('msg1', true)).toEqual({ confirmed: true })
    postSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.confirmProposedAction('msg1', false)).rejects.toThrow(
      'Failed to confirm action',
    )

    // createNode, createEdge, updateEdge, deleteEdge
    postSpy.mockResolvedValueOnce({ ok: true, data: { id: 'n9' } })
    expect(await mindMapService.createNode('m1', { label: 'Node' })).toEqual({ id: 'n9' })
    postSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.createNode('m1', { label: 'Node' })).rejects.toThrow(
      'Failed to create node',
    )

    postSpy.mockResolvedValueOnce({ ok: true, data: { id: 'e9' } })
    expect(
      await mindMapService.createEdge('m1', { source_node_id: 'a', target_node_id: 'b' }),
    ).toEqual({ id: 'e9' })
    postSpy.mockResolvedValueOnce({ ok: false })
    await expect(
      mindMapService.createEdge('m1', { source_node_id: 'a', target_node_id: 'b' }),
    ).rejects.toThrow('Failed to create edge')

    patchSpy.mockResolvedValueOnce({ ok: true, data: { id: 'e9', label: 'rel' } })
    expect(await mindMapService.updateEdge('m1', 'e9', { label: 'rel' })).toEqual({
      id: 'e9',
      label: 'rel',
    })
    patchSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.updateEdge('m1', 'e9', {})).rejects.toThrow('Failed to update edge')

    delSpy.mockResolvedValueOnce({ ok: true, data: { ok: true } })
    expect(await mindMapService.deleteEdge('m1', 'e9')).toEqual({ ok: true })
    delSpy.mockResolvedValueOnce({ ok: false })
    await expect(mindMapService.deleteEdge('m1', 'e9')).rejects.toThrow('Failed to delete edge')
  })

  it('exportService covers exportMindMap (PNG/PDF, full/viewport, errors) and SVG geometry branches', async () => {
    // Missing container
    await expect(exportMindMap({ mapTitle: 'Test' })).rejects.toThrow('Export target not found')

    // Setup DOM container
    const container = document.createElement('div')
    container.id = 'mindmap-canvas-export'
    const controls = document.createElement('div')
    controls.className = 'react-flow__controls'
    container.appendChild(controls)
    document.body.appendChild(container)

    if (!URL.createObjectURL) URL.createObjectURL = vi.fn(() => 'blob:mock')
    else vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock')
    if (!URL.revokeObjectURL) URL.revokeObjectURL = vi.fn()
    else vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    const makeMockCanvas = (blobVal = new Blob(['png'], { type: 'image/png' })) => ({
      width: 800,
      height: 600,
      toBlob: (cb) => cb(blobVal),
      toDataURL: () => 'data:image/png;base64,AAA',
    })

    // 1. PNG full-map export with raf & viewport restore
    mockHtml2Canvas.mockImplementationOnce(async (_el, cfg) => {
      expect(cfg.ignoreElements(controls)).toBe(true)
      cfg.onclone(document, container)
      return makeMockCanvas()
    })

    const origRaf = globalThis.requestAnimationFrame
    globalThis.requestAnimationFrame = (cb) => {
      cb(0)
      return 1
    }

    const onProgress = vi.fn()
    const onStage = vi.fn()
    const flowApi = {
      getViewport: () => ({ x: 10, y: 20, zoom: 1 }),
      fitAllNodes: vi.fn().mockResolvedValue(undefined),
      setViewport: vi.fn().mockResolvedValue(undefined),
    }

    const pngRes = await exportMindMap({
      mapTitle: 'My Map',
      options: { format: 'png', scope: 'full', background: 'transparent', scale: '2x' },
      onProgress,
      onStage,
      flowApi,
    })
    expect(pngRes).toEqual({ fileName: 'my_map_mindmap.png', format: 'png' })
    expect(flowApi.fitAllNodes).toHaveBeenCalled()
    expect(flowApi.setViewport).toHaveBeenCalledWith({ x: 10, y: 20, zoom: 1 })
    expect(onProgress).toHaveBeenCalledWith(100)
    expect(onStage).toHaveBeenCalledWith('Export complete')

    // 2. PDF viewport export (Letter, landscape, dark, short hex #fff) + setViewport throw swallowed
    globalThis.requestAnimationFrame = origRaf
    mockHtml2Canvas.mockResolvedValueOnce(makeMockCanvas())
    const flowApiFailRestore = {
      getViewport: () => ({ x: 0, y: 0, zoom: 1 }),
      setViewport: vi.fn().mockRejectedValue(new Error('restore failed')),
    }
    const pdfRes = await exportMindMap({
      mapTitle: 'Report',
      options: {
        format: 'pdf',
        pageSize: 'Letter',
        orientation: 'landscape',
        background: 'dark',
        scope: 'viewport',
      },
      flowApi: flowApiFailRestore,
    })
    expect(pdfRes).toEqual({ fileName: 'report_mindmap.pdf', format: 'pdf' })
    expect(mockPdfSave).toHaveBeenCalledWith('report_mindmap.pdf')

    // 3. PNG toBlob returns null -> rejects
    mockHtml2Canvas.mockResolvedValueOnce(makeMockCanvas(null))
    await expect(
      exportMindMap({
        mapTitle: 'FailPng',
        options: { format: 'png' },
      }),
    ).rejects.toThrow('Failed to encode the PNG image.')

    // 4. waitForAnimationFrames when requestAnimationFrame undefined
    const savedRaf = globalThis.requestAnimationFrame
    globalThis.requestAnimationFrame = undefined
    mockHtml2Canvas.mockResolvedValueOnce(makeMockCanvas())
    await exportMindMap({
      mapTitle: 'NoRaf',
      options: { format: 'png', scope: 'full' },
      flowApi: { getViewport: () => null, fitAllNodes: vi.fn().mockResolvedValue(undefined) },
    })
    globalThis.requestAnimationFrame = savedRaf

    // 5. extractPathBounds edge cases: H, V, A, S, Z, bad/incomplete tokens
    expect(extractPathBounds('')).toBeNull()
    expect(
      extractPathBounds('M 0 0 H 50 h 10 V 40 v 10 A 10 10 0 0 1 80 70 a 5 5 0 0 0 5 5 Z'),
    ).toEqual(expect.objectContaining({ x: 0, y: 0 }))
    expect(extractPathBounds('M 10 10 Q 20 5 30 10 S 40 20')).toEqual(
      expect.objectContaining({ x: 10, y: 5 }),
    )
    expect(extractPathBounds('M 0 0 H bad')).toEqual({ x: 0, y: 0, width: 0, height: 0 })
    expect(extractPathBounds('M 0 0 V bad')).toEqual({ x: 0, y: 0, width: 0, height: 0 })
    expect(extractPathBounds('M 0 0 A 1 2')).toEqual({ x: 0, y: 0, width: 0, height: 0 })
    expect(extractPathBounds('M 0 0 C 1 2')).toEqual({ x: 0, y: 0, width: 0, height: 0 })
    expect(extractPathBounds('M 0 0 Q 1')).toEqual({ x: 0, y: 0, width: 0, height: 0 })
    expect(extractPathBounds('M bad')).toBeNull()
    expect(extractPathBounds('Z')).toEqual({ x: 0, y: 0, width: 0, height: 0 })

    // 6. prepareClonedCanvasForExport with rect, text, getBBox throwing/valid, custom fill
    const cloneRoot = document.createElement('div')
    cloneRoot.innerHTML = `
      <div class="react-flow__edges">
        <svg class="react-flow__marker"><defs><marker id="m"></marker></defs></svg>
        <svg id="svg-rect-text">
          <rect x="10" y="20" width="30" height="40" />
          <text x="50" y="60">Hello</text>
          <path class="react-flow__edge-path" d="M 0 0 L 10 10" fill="#ff0000" marker-end="url(#m)" />
        </svg>
        <svg id="svg-empty"></svg>
        <svg id="svg-bbox"></svg>
      </div>
    `
    const svgRectText = cloneRoot.querySelector('#svg-rect-text')
    svgRectText.getBBox = () => {
      throw new Error('not rendered')
    }
    const svgBbox = cloneRoot.querySelector('#svg-bbox')
    svgBbox.getBBox = () => ({ x: 5, y: 5, width: 40, height: 20 })

    prepareClonedCanvasForExport(document, cloneRoot)
    expect(svgBbox.getAttribute('viewBox')).toBe('-19 -19 88 68')
    expect(svgRectText.querySelector('defs')).not.toBeNull()

    container.remove()
  })
})

describe('Coverage: AuthContext & MindMapContext', () => {
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
    localStorage.clear()
  })

  it('useAuth throws outside AuthProvider and AuthProvider covers all flows', async () => {
    function OrphanAuth() {
      useAuth()
      return null
    }
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    expect(() => render(<OrphanAuth />)).toThrow('useAuth must be used within an AuthProvider')
    errSpy.mockRestore()

    // 1. initAuth returns 401 -> clears user
    vi.spyOn(authService, 'getCurrentUser').mockReturnValue({ id: 'u0', email: 'old@x.com' })
    vi.spyOn(authService, 'getMe')
      .mockResolvedValueOnce({ success: false, status: 401 })
      .mockResolvedValueOnce({ success: true, user: { id: 'u2', email: 'oauth@x.com' } })
      .mockResolvedValueOnce({ success: false, status: 500 })
      .mockRejectedValueOnce(new Error('network'))

    vi.spyOn(authService, 'login').mockResolvedValue({
      success: true,
      user: { id: 'u1', email: 'a@b.com' },
    })
    vi.spyOn(authService, 'register').mockResolvedValue({ success: true })
    vi.spyOn(authService, 'loginWithGoogle').mockResolvedValue({
      success: true,
      user: { id: 'u1', email: 'a@b.com' },
    })
    vi.spyOn(authService, 'logout').mockResolvedValue({ success: true })

    let api
    function Consumer() {
      api = useAuth()
      return <div data-testid="auth-user">{api.user?.email || 'none'}</div>
    }

    render(
      <AuthProvider>
        <Consumer />
      </AuthProvider>,
    )

    await waitFor(() => expect(api.isInitializing).toBe(false))
    expect(screen.getByTestId('auth-user').textContent).toBe('none')

    await act(async () => {
      await api.login('a@b.com', 'pw')
    })
    expect(screen.getByTestId('auth-user').textContent).toBe('a@b.com')

    await act(async () => {
      await api.register('A', 'a@b.com', 'pw')
      await api.loginWithGoogle()
    })

    // hydrateFromOAuth success, fail, throw
    let res1, res2, res3
    await act(async () => {
      res1 = await api.hydrateFromOAuth()
      res2 = await api.hydrateFromOAuth()
      res3 = await api.hydrateFromOAuth()
    })
    expect(res1.success).toBe(true)
    expect(res2.success).toBe(false)
    expect(res3.success).toBe(false)

    await act(async () => {
      await api.logout()
    })
    expect(screen.getByTestId('auth-user').textContent).toBe('none')

    // 2. initAuth throws -> caught and sets user null
    cleanup()
    vi.spyOn(authService, 'getMe').mockRejectedValueOnce(new Error('init fail'))
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})
    render(
      <AuthProvider>
        <Consumer />
      </AuthProvider>,
    )
    await waitFor(() => expect(api.isInitializing).toBe(false))
    expect(warnSpy).toHaveBeenCalled()
  })

  it('useMindMap throws outside MindMapProvider and MindMapProvider covers pagination, search, CRUD, bookmarks, snapshots', async () => {
    function OrphanMap() {
      useMindMap()
      return null
    }
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    expect(() => render(<OrphanMap />)).toThrow('useMindMap must be used within a MindMapProvider')
    errSpy.mockRestore()

    const page1 = Array.from({ length: 20 }, (_, i) => ({
      id: `m-${i}`,
      title: `Map ${i}`,
    }))
    const page2 = [
      { id: 'm-19', title: 'Duplicate' },
      { id: 'm-20', title: 'Map 20' },
    ]

    vi.spyOn(mindMapService, 'getMaps')
      .mockResolvedValueOnce(page1)
      .mockResolvedValueOnce(page2)
      .mockRejectedValueOnce(new Error('fetch err'))
    vi.spyOn(mindMapService, 'searchMaps')
      .mockResolvedValueOnce([{ id: 'm-1', title: 'Found' }])
      .mockRejectedValueOnce(new Error('search err'))
    vi.spyOn(mindMapService, 'createMap')
      .mockResolvedValueOnce({ id: 'm-new', title: 'Created' })
      .mockRejectedValueOnce(new Error('create err'))
    vi.spyOn(mindMapService, 'updateMap')
      .mockResolvedValueOnce({ id: 'm-new', title: 'Renamed' })
      .mockRejectedValueOnce(new Error('update err'))
    vi.spyOn(mindMapService, 'deleteMap')
      .mockResolvedValueOnce({ deleted: true })
      .mockRejectedValueOnce(new Error('delete err'))
    vi.spyOn(mindMapService, 'getSnapshots')
      .mockResolvedValueOnce([{ id: 's1', version_number: 1 }])
      .mockRejectedValueOnce(new Error('snap err'))
    vi.spyOn(mindMapService, 'restoreSnapshot').mockResolvedValueOnce({
      snapshot_data: { nodes: [{ id: 'n1' }], edges: [] },
    })

    let ctx
    function MapConsumer() {
      ctx = useMindMap()
      return <div data-testid="map-count">{ctx.maps.length}</div>
    }

    render(
      <MindMapProvider>
        <MapConsumer />
      </MindMapProvider>,
    )

    await waitFor(() => expect(ctx.maps).toHaveLength(20))
    expect(ctx.hasMoreMaps).toBe(true)

    // loadMoreMaps deduplicates m-19 and appends m-20
    await act(async () => {
      await ctx.loadMoreMaps()
    })
    expect(ctx.maps).toHaveLength(21)
    expect(ctx.hasMoreMaps).toBe(false)

    // loadMoreMaps early return when !hasMoreMaps
    await act(async () => {
      expect(await ctx.loadMoreMaps()).toEqual([])
    })

    // searchMindMaps: empty, success, error
    await act(async () => {
      expect(await ctx.searchMindMaps('   ')).toEqual([])
      expect(await ctx.searchMindMaps('Found')).toHaveLength(1)
      expect(await ctx.searchMindMaps('Err')).toEqual([])
    })
    expect(ctx.searchError).toBe('search err')

    // createMap, updateMap (matching activeMap), deleteMap (matching activeMap)
    await act(async () => {
      await ctx.createMap({ title: 'Created' })
    })
    expect(ctx.activeMap?.id).toBe('m-new')

    await act(async () => {
      await ctx.updateMap('m-new', { title: 'Renamed' })
    })
    expect(ctx.activeMap?.title).toBe('Renamed')

    // toggleBookmark add + remove
    act(() => {
      ctx.toggleBookmark('m-new')
    })
    expect(ctx.maps.find((m) => m.id === 'm-new')?.bookmarked).toBe(true)
    act(() => {
      ctx.toggleBookmark('m-new')
    })
    expect(ctx.maps.find((m) => m.id === 'm-new')?.bookmarked).toBe(false)

    await act(async () => {
      await ctx.deleteMap('m-new')
    })
    expect(ctx.activeMap).toBeNull()

    // Error paths for create, update, delete, fetchMaps
    vi.spyOn(console, 'error').mockImplementation(() => {})
    await act(async () => {
      await expect(ctx.createMap({ title: 'x' })).rejects.toThrow('create err')
      await expect(ctx.updateMap('m-0', {})).rejects.toThrow('update err')
      await expect(ctx.deleteMap('m-0')).rejects.toThrow('delete err')
      expect(await ctx.fetchMaps()).toEqual([])
    })
    expect(ctx.error).toBe('fetch err')

    // Snapshots load success, error, restore
    await act(async () => {
      expect(await ctx.loadSnapshots('m-0')).toHaveLength(1)
      expect(await ctx.loadSnapshots('m-0')).toEqual([])
      expect(await ctx.restoreSnapshot('m-0', 's1')).toEqual({
        nodes: [{ id: 'n1' }],
        edges: [],
      })
    })
  })
})
