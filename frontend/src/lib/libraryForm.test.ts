import { describe, expect, it } from 'vitest'

import type { LibraryDTO } from '@/api/types'
import {
  emptyLibraryForm,
  formFromLibrary,
  libraryCreatePayload,
  libraryUpdatePayload,
  validateLibraryForm,
} from '@/lib/libraryForm'

describe('libraryForm', () => {
  it('requires name, endpoint, and root path', () => {
    const form = emptyLibraryForm()
    const errors = validateLibraryForm(form)
    expect(errors.name).toBeTruthy()
    expect(errors.endpointId).toBeTruthy()
    expect(errors.rootPath).toBeTruthy()
  })

  it('validates concurrency and thresholds', () => {
    const form = {
      ...emptyLibraryForm(),
      name: 'Movies',
      endpointId: 'ep_1',
      rootPath: '/Movies',
      writeConcurrency: '17',
      autoThreshold: '80',
      reviewThreshold: '90',
    }
    const errors = validateLibraryForm(form)
    expect(errors.writeConcurrency).toBeTruthy()
    expect(errors.reviewThreshold).toBeTruthy()
  })

  it('builds a create payload with schedule and metadata target', () => {
    const form = {
      ...emptyLibraryForm(),
      name: 'Movies',
      mediaType: 'movie' as const,
      endpointId: 'ep_1',
      rootPath: '/Movies',
      policy: 'auto' as const,
      autoThreshold: '92',
      reviewThreshold: '60',
      writeConcurrency: '6',
      templateId: 'tpl_1',
      metadataTarget: 'both' as const,
      scheduleEnabled: true,
      scheduleMode: 'interval' as const,
      intervalMinutes: '30',
    }

    const payload = libraryCreatePayload(form)
    expect(payload).toMatchObject({
      name: 'Movies',
      endpoint_id: 'ep_1',
      root_path: '/Movies',
      media_type: 'movie',
      naming_template_id: 'tpl_1',
      apply_policy: 'auto',
      auto_threshold: 92,
      review_threshold: 60,
      write_concurrency: 6,
      strm_options: { metadata_target: 'both' },
      schedule: { enabled: true, mode: 'interval', interval_minutes: 30 },
    })
  })

  it('builds an update payload without endpoint or media type', () => {
    const library = {
      id: 'lib_1',
      name: 'Movies',
      endpoint_id: 'ep_1',
      root_path: '/Movies',
      media_type: 'movie',
      naming_template_id: null,
      provider_priority: [],
      apply_policy: 'review_all',
      auto_threshold: 90,
      review_threshold: 60,
      write_concurrency: 4,
      scan_options: {},
      strm_options: {
        metadata_target: 'source',
        mirror: { endpoint_id: 'ep_2', root_path: '/mirror' },
        strm_targets: [{ endpoint_id: 'ep_3', root_path: '/strm' }],
        url_strategy: 'direct',
        content_template: '{{ playback_url }}',
      },
      schedule: {
        enabled: false,
        mode: 'interval',
        interval_minutes: 60,
        cron: null,
      },
      enabled: true,
      stats: {
        item_count: 0,
        review_count: 0,
        missing_count: 0,
        last_run_at: null,
        last_run_status: null,
      },
      created_at: '',
      updated_at: '',
    } as unknown as LibraryDTO

    const form = formFromLibrary(library)
    const payload = libraryUpdatePayload(form)
    expect(payload).not.toHaveProperty('endpoint_id')
    expect(payload).not.toHaveProperty('media_type')
    expect(payload).toMatchObject({
      name: 'Movies',
      root_path: '/Movies',
      apply_policy: 'review_all',
    })
    expect(payload.strm_options).toEqual({
      metadata_target: 'source',
      mirror: { endpoint_id: 'ep_2', root_path: '/mirror' },
      strm_targets: [{ endpoint_id: 'ep_3', root_path: '/strm' }],
      url_strategy: 'direct',
      content_template: '{{ playback_url }}',
    })
  })
})
