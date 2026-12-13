import { describe, expect, it } from 'vitest'

import {
  embyUpdatePayload,
  previewTemplate,
  providerUpdatePayload,
} from '@/lib/settings'

describe('providerUpdatePayload', () => {
  it('maps TMDB secrets to api_key', () => {
    expect(
      providerUpdatePayload('tmdb', {
        enabled: true,
        priority: '10',
        secret: 'abcd',
      }),
    ).toEqual({ provider: 'tmdb', enabled: true, priority: 10, api_key: 'abcd' })
  })

  it('maps Bangumi secrets to token and omits blanks', () => {
    expect(
      providerUpdatePayload('bangumi', {
        enabled: false,
        priority: '20',
        secret: ' bg ',
      }),
    ).toEqual({ provider: 'bangumi', enabled: false, priority: 20, token: 'bg' })

    expect(
      providerUpdatePayload('bangumi', {
        enabled: true,
        priority: '20',
        secret: '',
      }),
    ).toEqual({ provider: 'bangumi', enabled: true, priority: 20 })
  })
})

describe('embyUpdatePayload', () => {
  const pathMappings = [
    { source_prefix: '/mnt/media', target_prefix: '/data/media' },
  ]

  it('keeps the key with an empty string and clears with the flag', () => {
    const mappings = [
      { library_id: 'lib_1', emby_library: 'Movies', emby_item_id: '42' },
    ]
    expect(
      embyUpdatePayload({
        baseUrl: 'http://emby.local:8096',
        apiKey: '',
        clearKey: false,
        mappings,
        pathMappings,
      }),
    ).toMatchObject({
      base_url: 'http://emby.local:8096',
      api_key: '',
      library_mappings: mappings,
      path_mappings: pathMappings,
    })

    expect(
      embyUpdatePayload({
        baseUrl: 'http://emby.local:8096',
        apiKey: '',
        clearKey: true,
        mappings,
        pathMappings,
      }).api_key,
    ).toBeNull()
  })

  it('drops blank path mapping rows', () => {
    expect(
      embyUpdatePayload({
        baseUrl: '',
        apiKey: '',
        clearKey: false,
        mappings: [],
        pathMappings: [
          { source_prefix: '  ', target_prefix: '/data/media' },
          { source_prefix: '/mnt/media', target_prefix: ' ' },
        ],
      }).path_mappings,
    ).toEqual([])
  })
})

describe('previewTemplate', () => {
  it('substitutes sample values', () => {
    expect(
      previewTemplate(
        '{{ title }}/Season {{ season }}/{{ title }} - S{{ season }}E{{ episode }}{{ ext }}',
      ),
    ).toBe('沙丘：第二部/Season 01/沙丘：第二部 - S01E03.mkv')
  })

  it('drops unknown variables', () => {
    expect(previewTemplate('{{ title }}{{ nope }}')).toBe('沙丘：第二部')
  })

  it('renders the default Jinja filters and conditionals', () => {
    expect(
      previewTemplate(
        '{{ title }}/Season {{ "%02d"|format(season) }}/{{ title }} - S{{ "%02d"|format(season) }}E{{ "%02d"|format(episode) }}{% if episode_end and episode_end != episode %}-E{{ "%02d"|format(episode_end) }}{% endif %}{% if episode_title %} - {{ episode_title }}{% endif %}{{ ext }}',
      ),
    ).toBe('沙丘：第二部/Season 01/沙丘：第二部 - S01E03 - 沙丘.mkv')
  })
})
