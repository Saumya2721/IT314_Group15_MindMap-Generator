import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '../services/apiClient'
import { mindMapService } from '../services/mindMapService'

vi.mock('../services/apiClient', () => ({
  apiClient: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

const mapId = 'map-1'
const nodeId = 'node-1'
const graph = { nodes: [{ id: nodeId }], edges: [] }
const mapPath = '/api/maps/map-1'
const nodePath = mapPath + '/nodes/' + nodeId

beforeEach(() => vi.resetAllMocks())

describe('map listing and creation', () => {
  const row = { id: mapId, title: 'A graph' }

  it('requests sorted pages and normalizes cards for the dashboard', async () => {
    apiClient.get.mockResolvedValue({ ok: true, data: [row] })
    expect(await mindMapService.getMaps({ limit: 4, offset: 8, sort: 'updated_at' })).toEqual([
      { ...row, lastEdited: 'Recently', bookmarked: false },
    ])
    expect(apiClient.get).toHaveBeenCalledWith('/api/maps?limit=4&offset=8&sort=updated_at')
  })

  it('trims the search term and passes reserved URL characters as query data', async () => {
    apiClient.get.mockResolvedValue({ ok: true, data: [row] })
    expect(await mindMapService.searchMaps(' A & B ', 3)).toEqual([
      { ...row, lastEdited: 'Recently', bookmarked: false },
    ])
    expect(apiClient.get).toHaveBeenCalledWith('/api/maps?q=A%20%26%20B&limit=3')
  })

  it('loads a single map and trims the title when creating one', async () => {
    apiClient.get.mockResolvedValue({ ok: true, data: row })
    apiClient.post.mockResolvedValue({ ok: true, data: row })
    expect(await mindMapService.getMapById(mapId)).toEqual({ ...row, lastEdited: 'Recently' })
    expect(await mindMapService.createMap({ title: '  A graph ' })).toEqual({
      ...row,
      lastEdited: 'Just now',
      bookmarked: false,
    })
    expect(apiClient.get).toHaveBeenCalledWith(mapPath)
    expect(apiClient.post).toHaveBeenCalledWith('/api/maps', { title: 'A graph' })
  })

  it('preserves false and zero values in map updates', async () => {
    apiClient.patch.mockResolvedValue({ ok: true, data: row })
    const patch = { title: 'A graph', is_public: false, view_x: 0, view_y: -20, view_zoom: 1 }
    expect(await mindMapService.updateMap(mapId, { ...patch, title: ' A graph ' })).toBe(row)
    expect(apiClient.patch).toHaveBeenCalledWith(mapPath, patch)
  })
})

describe('generation and flow versions', () => {
  it('creates multipart inputs and includes only File objects', async () => {
    apiClient.post.mockResolvedValue({ ok: true, data: { job_id: 'job-1' } })
    const uploaded = new File(['notes'], 'seed.txt', { type: 'text/plain' })
    const result = await mindMapService.generateMap(mapId, {
      topic: ' Graph theory ',
      ideas: ' Trees ',
      files: [uploaded, { name: 'ignored' }],
      seedUrl: ' https://example.org/seed ',
    })
    expect(result).toEqual({ job_id: 'job-1' })
    const [path, body] = apiClient.post.mock.calls[0]
    expect(path).toBe(mapPath + '/generate')
    expect(body).toBeInstanceOf(FormData)
    expect(body.get('topic')).toBe('Graph theory')
    expect(body.get('ideas')).toBe('Trees')
    expect(body.get('detail_level')).toBe('overview')
    expect(body.get('purpose')).toBe('general')
    expect(body.get('seed_url')).toBe('https://example.org/seed')
    expect(body.getAll('files').map((file) => file.name)).toEqual(['seed.txt'])
  })

  it('returns null when there is no latest job and preserves version zero on graph save', async () => {
    apiClient.get.mockResolvedValue({ ok: true, data: {} })
    expect(await mindMapService.getLatestJob(mapId)).toBeNull()
    expect(apiClient.get).toHaveBeenCalledWith(mapPath + '/jobs/latest')
    apiClient.patch.mockResolvedValue({ ok: true, data: { version: 1 } })
    expect(await mindMapService.updateMapGraph(mapId, { ...graph, expected_version: 0 })).toEqual({
      version: 1,
    })
    expect(apiClient.patch).toHaveBeenNthCalledWith(1, mapPath + '/graph', {
      ...graph,
      expected_version: 0,
    })
    await mindMapService.updateMapGraph(mapId, { ...graph, expected_version: null })
    expect(apiClient.patch).toHaveBeenNthCalledWith(2, mapPath + '/graph', graph)
  })

  it('normalizes snapshot metadata for older responses and preserves explicit counts', async () => {
    apiClient.get.mockResolvedValue({
      ok: true,
      data: [
        { id: 'v2', version_number: 2, nodes_count: 0, edges_count: 0, label: 'Checkpoint' },
        { id: 'v1', version_number: 1, snapshot_data: graph },
      ],
    })
    expect(await mindMapService.getSnapshots(mapId)).toMatchObject([
      {
        id: 'v2',
        label: 'Checkpoint',
        nodes_count: 0,
        edges_count: 0,
        snapshot_data: { nodes: [], edges: [] },
      },
      { id: 'v1', label: 'Version 1', nodes_count: 1, edges_count: 0, snapshot_data: graph },
    ])
    apiClient.get.mockResolvedValueOnce({ ok: true, data: null })
    await expect(mindMapService.getSnapshotDetail(mapId, 'v2')).rejects.toThrow(
      'Snapshot not found',
    )
    apiClient.get.mockResolvedValueOnce({ ok: true, data: { id: 'v1' } })
    expect(await mindMapService.getSnapshotDetail(mapId, 'v1')).toEqual({
      id: 'v1',
      snapshot_data: { nodes: [], edges: [] },
    })
  })
})

const writeCases = [
  ['deleteMap', [mapId], 'delete', [mapPath]],
  ['getMapGraph', [mapId], 'get', [mapPath + '/graph']],
  ['pollJobStatus', [mapId, 'job-1'], 'get', [mapPath + '/jobs/job-1']],
  [
    'cancelJob',
    [mapId, 'job-1', { delete_empty_draft: true }],
    'post',
    [mapPath + '/jobs/job-1/cancel', { delete_empty_draft: true }],
  ],
  [
    'regenerateMap',
    [mapId, { instruction: ' Update graph ' }],
    'post',
    [mapPath + '/regenerate', { instruction: 'Update graph', detail_level: 'overview' }],
  ],
  [
    'regenerateBranch',
    [mapId, nodeId, { instruction: ' Expand ', detail_level: 'detailed' }],
    'post',
    [nodePath + '/regenerate', { instruction: 'Expand', detail_level: 'detailed' }],
  ],
  ['getNodeComments', [mapId, nodeId], 'get', [nodePath + '/comments']],
  [
    'createNodeComment',
    [mapId, nodeId, ' Clarify '],
    'post',
    [nodePath + '/comments', { content: 'Clarify' }],
  ],
  [
    'updateNodeComment',
    [mapId, nodeId, 'c1', { content: ' Updated ', resolved: true }],
    'patch',
    [nodePath + '/comments/c1', { content: 'Updated', status: 'resolved' }],
  ],
  [
    'updateNodeComment',
    [mapId, nodeId, 'c1', { status: 'open', resolved: true }],
    'patch',
    [nodePath + '/comments/c1', { status: 'open' }],
  ],
  ['deleteNodeComment', [mapId, nodeId, 'c1'], 'delete', [nodePath + '/comments/c1']],
  ['getChatHistory', [mapId], 'get', [mapPath + '/chat']],
  [
    'sendChatMessage',
    [mapId, 'Explain this', null, nodeId],
    'post',
    [
      '/api/chat/messages',
      { map_id: mapId, content: 'Explain this', proposed_action: null, target_node_id: nodeId },
    ],
  ],
  [
    'confirmProposedAction',
    ['message-1', false],
    'post',
    ['/api/chat/actions/message-1/confirm', { is_confirmed: false }],
  ],
  [
    'createNode',
    [mapId, { label: 'Leaf', parent_node_id: 'root' }],
    'post',
    [
      mapPath + '/nodes',
      {
        label: 'Leaf',
        node_type: 'concept',
        description: '',
        pos_x: 0,
        pos_y: 0,
        parent_node_id: 'root',
      },
    ],
  ],
  [
    'createEdge',
    [mapId, { source_node_id: 'root', target_node_id: nodeId }],
    'post',
    [mapPath + '/edges', { source_node_id: 'root', target_node_id: nodeId, label: '' }],
  ],
  [
    'updateEdge',
    [mapId, 'e1', { target_node_id: 'new' }],
    'patch',
    [mapPath + '/edges/e1', { target_node_id: 'new' }],
  ],
  ['deleteEdge', [mapId, 'e1'], 'delete', [mapPath + '/edges/e1']],
  ['restoreSnapshot', [mapId, 'v1'], 'post', [mapPath + '/snapshots/v1/restore']],
  ['deleteSnapshot', [mapId, 'v1'], 'delete', [mapPath + '/snapshots/v1']],
]

describe('map API contracts', () => {
  it.each(writeCases)(
    'sends the correct request for %s',
    async (method, args, verb, expectedCall) => {
      apiClient[verb].mockResolvedValue({ ok: true, data: { id: 'result' } })
      expect(await mindMapService[method](...args)).toEqual({ id: 'result' })
      expect(apiClient[verb]).toHaveBeenCalledExactlyOnceWith(...expectedCall)
    },
  )

  it.each(writeCases)('preserves a server error for %s', async (method, args, verb) => {
    apiClient[verb].mockResolvedValue({ ok: false, error: 'Request rejected' })
    await expect(mindMapService[method](...args)).rejects.toThrow('Request rejected')
  })

  it.each([
    ['getMaps', [], 'get', /fetch mind maps/],
    ['searchMaps', ['trees'], 'get', /search mind maps/],
    ['getMapById', [mapId], 'get', /not found/],
    ['createMap', [{}], 'post', /create mind map/],
    ['updateMap', [mapId, {}], 'patch', /update mind map/],
    ['getLatestJob', [mapId], 'get', /query latest job/],
    ['generateMap', [mapId, {}], 'post', /initiate map generation/],
    ['getSnapshots', [mapId], 'get', /fetch snapshots/],
    ['getSnapshotDetail', [mapId, 'v1'], 'get', /fetch snapshot/],
    ['updateMapGraph', [mapId, graph], 'patch', /update mind map graph/],
  ])(
    'provides a fallback when %s fails without an error detail',
    async (method, args, verb, text) => {
      apiClient[verb].mockResolvedValue({ ok: false })
      await expect(mindMapService[method](...args)).rejects.toThrow(text)
    },
  )
})
