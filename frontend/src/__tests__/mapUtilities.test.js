import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  findStructuralRootNode,
  getDescendantNodeIds,
  isRootNode,
  validateConnection,
  wouldCreateCycle,
} from '../utils/connectionGuards'
import { formatRelativeTime, getUserAvatar } from '../utils/formatters'
import { transformBackendGraph } from '../utils/layout'
import {
  formatFileSize,
  getFileExtension,
  MAX_OFFICE_FILE_BYTES,
  MAX_SEED_URL_LENGTH,
  MAX_STANDARD_FILE_BYTES,
  validateFile,
  validateSeedUrl,
} from '../utils/uploadValidation'

afterEach(() => vi.useRealTimers())

describe('relative time and avatars', () => {
  it.each([
    [undefined, 'Recently'],
    ['invalid date', 'invalid date'],
    ['2026-12-03T12:00:00', 'Just now'],
    ['2026-12-03T11:58:00', '2m ago'],
    ['2026-12-03T09:00:00', '3h ago'],
    ['2026-12-02T09:00:00', 'Yesterday'],
    ['2026-11-30T12:00:00', '3d ago'],
    ['2026-11-01T12:00:00', 'Nov 1'],
    ['2025-11-01T12:00:00', 'Nov 1, 2025'],
  ])('formats %s', (input, expected) => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2026, 11, 3, 12))
    expect(formatRelativeTime(input)).toBe(expected)
  })

  it('falls back when a timestamp cannot be converted', () => {
    expect(formatRelativeTime(Symbol('unusable timestamp'))).toBe('Recently')
  })

  it('prefers a saved avatar, then the encoded display name or email', () => {
    expect(getUserAvatar({ avatar: '/avatar.png', name: 'A B' })).toBe('/avatar.png')
    expect(getUserAvatar({ avatar: ' ', name: 'Ada & Co' })).toContain('name=Ada%20%26%20Co&')
    expect(getUserAvatar({ email: 'student@example.com' })).toContain('name=student&')
    expect(getUserAvatar()).toContain('name=User&')
  })
})

describe('legacy map layout', () => {
  it('returns no graph when there are no nodes', () => {
    expect(transformBackendGraph(null)).toEqual([])
  })

  it('lays out a root, sibling branches and distinct leaves', () => {
    const nodes = [
      { id: 1, label: 'Main idea' },
      { id: 2 },
      { id: 3 },
      { id: 4, description: 'First leaf' },
      { id: 5, node_data: { category: 'Example' } },
    ]
    const edges = [
      { source_node_id: 1, target_node_id: 2 },
      { source: 2, target: 4 },
      { source: 2, target: 5 },
      { source: 3 },
    ]
    expect(transformBackendGraph(nodes, edges)).toMatchObject([
      { id: '1', parentId: null, type: 'core', x: 80, y: 280, title: 'Main idea' },
      { id: '2', parentId: '1', type: 'branch', x: 480, y: 120 },
      { id: '3', parentId: '1', type: 'branch', x: 480, y: 300, title: 'Untitled Concept' },
      { id: '4', parentId: '2', type: 'leaf', x: 860, y: 240, subtitle: 'First leaf' },
      { id: '5', parentId: '2', type: 'leaf', x: 860, y: 330, category: 'Example' },
    ])
  })

  it('uses explicit root types and keeps persisted positions and styling', () => {
    const nodes = [
      { id: 'branch', pos_x: 420, pos_y: -90, background_color: '#123456' },
      { id: 'root', node_type: 'root', pos_x: 50, pos_y: 20 },
    ]
    const result = transformBackendGraph(nodes, [{ source: 'root', target: 'branch' }])
    expect(result[0]).toMatchObject({
      type: 'branch',
      parentId: 'root',
      x: 420,
      y: -90,
      tint: '#123456',
    })
    expect(result[1]).toMatchObject({ type: 'core', parentId: null, x: 50, y: 20 })
  })
})

describe('connection and descendant validation', () => {
  const nodes = [{ id: 'root' }, { id: 'a' }, { id: 'b' }, { id: 'leaf' }]
  const edges = [
    { source: 'root', target: 'a' },
    { source: 'root', target: 'b' },
    { source_node_id: 'a', target_node_id: 'leaf' },
    { source: 'b', target: 'leaf' },
  ]

  it.each([
    [{ source: 'a' }, /endpoints/],
    [{ source: 'a', target: 'a' }, /itself/],
    [{ source: 'leaf', target: 'root' }, /root/],
    [{ source: 'a', target: 'leaf' }, /already exists/],
    [{ source: 'leaf', target: 'a' }, /cyclical/],
  ])('rejects an invalid connection %j', (edge, reason) => {
    expect(validateConnection(nodes, edges, edge)).toMatchObject({
      valid: false,
      reason: expect.stringMatching(reason),
    })
  })

  it('allows a new connection between branches when it preserves the DAG', () => {
    expect(validateConnection(nodes, edges, { source: 'a', target: 'b' })).toEqual({
      valid: true,
    })
    expect(wouldCreateCycle(edges, null, 'root')).toBe(false)
  })

  it('detects a root by identity, explicit node type, or unique zero indegree', () => {
    expect(findStructuralRootNode(nodes, edges)).toEqual(nodes[0])
    expect(findStructuralRootNode()).toBeNull()
    expect(findStructuralRootNode(nodes, [])).toBeNull()
    const explicit = { id: 'r', node_type: 'root' }
    expect(findStructuralRootNode([explicit, ...nodes])).toBe(explicit)
    expect(findStructuralRootNode([explicit, { ...explicit, id: 'second' }])).toBeNull()
    expect(isRootNode(explicit)).toBe(true)
    expect(isRootNode('r', [explicit])).toBe(true)
    expect(isRootNode(null)).toBe(false)
    expect(isRootNode('a', nodes, edges)).toBe(false)
  })

  it('returns each shared descendant once even when reachable by two paths', () => {
    expect(getDescendantNodeIds(edges, 'root')).toEqual(['a', 'b', 'leaf'])
    expect(getDescendantNodeIds(edges, 'leaf')).toEqual([])
    expect(getDescendantNodeIds(null, 'root')).toEqual([])
  })
})

describe('upload validation', () => {
  it('formats sizes and normalizes extensions', () => {
    expect(formatFileSize(-1)).toBe('0 KB')
    expect(formatFileSize(2048)).toBe('2.0 KB')
    expect(formatFileSize(1572864)).toBe('1.5 MB')
    expect(getFileExtension(' Notes.PDF ')).toBe('.pdf')
    expect(getFileExtension('notes.')).toBe('')
    expect(getFileExtension()).toBe('')
  })

  it.each([
    ['notes.DOCX', MAX_OFFICE_FILE_BYTES, '20 MB'],
    ['image.png', MAX_STANDARD_FILE_BYTES, '25 MB'],
  ])('enforces the exact size cap for %s', (name, limit, displayLimit) => {
    expect(validateFile({ name, size: limit })).toEqual({ isValid: true, error: null })
    expect(validateFile({ name, size: limit + 1 })).toMatchObject({
      isValid: false,
      error: expect.stringContaining(displayLimit),
    })
  })

  it('rejects invalid objects, unsupported types and empty files', () => {
    expect(validateFile(null).error).toMatch(/invalid file/i)
    expect(validateFile({ size: 1 }).error).toMatch(/unsupported file/i)
    expect(validateFile({ name: 'notes.zip', size: 1 }).error).toMatch(/.zip/)
    expect(validateFile({ name: 'notes.pdf', size: 0 }).error).toMatch(/empty/)
  })

  it.each([
    ['not a URL', /invalid URL format/i],
    ['ftp://example.org', /http/],
    ['https://hostname', /public domain/],
    ['http://localhost', /public address/],
    ['http://192.168.1.1', /public address/],
    ['http://[fd00::1]', /public address/],
  ])('rejects an invalid seed URL %s', (input, reason) => {
    expect(validateSeedUrl(input)).toMatchObject({
      isValid: false,
      error: expect.stringMatching(reason),
    })
  })

  it('accepts optional blanks and valid HTTP(S) URLs', () => {
    expect(validateSeedUrl('   ')).toEqual({ isValid: true, error: null })
    expect(validateSeedUrl(' https://example.org/data ')).toEqual({
      isValid: true,
      error: null,
    })
    expect(validateSeedUrl('http://8.8.8.8')).toEqual({ isValid: true, error: null })
  })

  it('rejects a URL just over the length limit', () => {
    const prefix = 'https://example.org/'
    const limit = prefix.padEnd(MAX_SEED_URL_LENGTH, 'a')
    expect(validateSeedUrl(limit)).toEqual({ isValid: true, error: null })
    expect(validateSeedUrl(limit + 'a').error).toMatch(/too long/)
  })
})
