import type {
  EmbyLibraryMappingDTO,
  EmbyPathMappingDTO,
  EmbySettingsUpdateDTO,
  ProviderConfigUpdateDTO,
} from '@/api/types'
import { renderTemplateString } from '@/lib/template'

export interface ProviderForm {
  enabled: boolean
  priority: string
  secret: string
}

export function providerUpdatePayload(
  provider: 'tmdb' | 'bangumi',
  form: ProviderForm,
): ProviderConfigUpdateDTO {
  const payload: ProviderConfigUpdateDTO = {
    provider,
    enabled: form.enabled,
    priority: Number(form.priority) || 0,
  }
  const secret = form.secret.trim()
  if (secret) {
    if (provider === 'tmdb') payload.api_key = secret
    else payload.token = secret
  }
  return payload
}

export interface EmbyForm {
  baseUrl: string
  apiKey: string
  clearKey: boolean
  mappings: EmbyLibraryMappingDTO[]
  pathMappings: EmbyPathMappingDTO[]
}

export function embyUpdatePayload(form: EmbyForm): EmbySettingsUpdateDTO {
  return {
    base_url: form.baseUrl.trim() || null,
    api_key: form.clearKey ? null : form.apiKey,
    library_mappings: form.mappings,
    path_mappings: form.pathMappings
      .map((mapping) => ({
        source_prefix: mapping.source_prefix.trim(),
        target_prefix: mapping.target_prefix.trim(),
      }))
      .filter((mapping) => mapping.source_prefix && mapping.target_prefix),
  }
}

const SAMPLE: Record<string, string> = {
  title: '沙丘：第二部',
  original_title: 'Dune: Part Two',
  year: '2024',
  season: '01',
  episode: '03',
  episode_end: '03',
  episode_title: '沙丘',
  ext: '.mkv',
  resolution: '2160p',
  source: 'WebDL',
  video_codec: 'HEVC',
  audio_codec: 'DDP5.1',
  group: 'WebDL',
}

export function previewTemplate(template: string): string {
  return renderTemplateString(template, SAMPLE)
}
