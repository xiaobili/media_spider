import type {
  LibraryCreateDTO,
  LibraryDTO,
  LibraryUpdateDTO,
} from '@/api/types'

export type FormMediaType = 'movie' | 'tv' | 'anime'
export type FormPolicy = 'review_all' | 'auto'
export type FormMetadataTarget = 'source' | 'mirror' | 'both'
export type FormScheduleMode = 'interval' | 'cron'

export interface LibraryFormState {
  name: string
  mediaType: FormMediaType
  endpointId: string
  rootPath: string
  policy: FormPolicy
  autoThreshold: string
  reviewThreshold: string
  writeConcurrency: string
  templateId: string
  metadataTarget: FormMetadataTarget
  mirror: { endpoint_id: string; root_path: string } | null
  strmTargets: Array<{ endpoint_id: string; root_path: string }>
  urlStrategy: 'direct' | 'resolver'
  contentTemplate: string
  scheduleEnabled: boolean
  scheduleMode: FormScheduleMode
  intervalMinutes: string
  cron: string
}

export function emptyLibraryForm(): LibraryFormState {
  return {
    name: '',
    mediaType: 'movie',
    endpointId: '',
    rootPath: '',
    policy: 'review_all',
    autoThreshold: '90',
    reviewThreshold: '60',
    writeConcurrency: '4',
    templateId: '',
    metadataTarget: 'both',
    mirror: null,
    strmTargets: [],
    urlStrategy: 'resolver',
    contentTemplate: '{{ playback_url }}\n',
    scheduleEnabled: false,
    scheduleMode: 'interval',
    intervalMinutes: '60',
    cron: '',
  }
}

export function formFromLibrary(library: LibraryDTO): LibraryFormState {
  return {
    name: library.name,
    mediaType: library.media_type,
    endpointId: library.endpoint_id,
    rootPath: library.root_path,
    policy: library.apply_policy,
    autoThreshold: String(library.auto_threshold),
    reviewThreshold: String(library.review_threshold),
    writeConcurrency: String(library.write_concurrency),
    templateId: library.naming_template_id ?? '',
    metadataTarget: library.strm_options.metadata_target ?? 'both',
    mirror: library.strm_options.mirror ?? null,
    strmTargets: library.strm_options.strm_targets ?? [],
    urlStrategy: library.strm_options.url_strategy ?? 'resolver',
    contentTemplate:
      library.strm_options.content_template ?? '{{ playback_url }}\n',
    scheduleEnabled: (library.schedule ?? { enabled: false }).enabled,
    scheduleMode: library.schedule?.mode ?? 'interval',
    intervalMinutes: String(library.schedule?.interval_minutes ?? 60),
    cron: library.schedule?.cron ?? '',
  }
}

export function validateLibraryForm(
  form: LibraryFormState,
): Record<string, string> {
  const errors: Record<string, string> = {}
  if (!form.name.trim()) errors.name = '请填写媒体库名称。'
  if (!form.endpointId) errors.endpointId = '请选择来源端点。'
  if (!form.rootPath.trim()) errors.rootPath = '请填写根路径。'
  else if (!form.rootPath.startsWith('/')) {
    errors.rootPath = '根路径必须以 / 开头。'
  }

  const auto = Number(form.autoThreshold)
  const review = Number(form.reviewThreshold)
  if (!Number.isInteger(auto) || auto < 0 || auto > 100) {
    errors.autoThreshold = '自动应用阈值必须是 0–100 的整数。'
  }
  if (!Number.isInteger(review) || review < 0 || review > 100) {
    errors.reviewThreshold = '审核阈值必须是 0–100 的整数。'
  } else if (auto < review) {
    errors.reviewThreshold = '自动阈值不能低于审核阈值。'
  }

  const concurrency = Number(form.writeConcurrency)
  if (!Number.isInteger(concurrency) || concurrency < 1 || concurrency > 16) {
    errors.writeConcurrency = '写并发数必须是 1–16 的整数。'
  }

  if (
    form.scheduleEnabled &&
    form.scheduleMode === 'cron' &&
    !form.cron.trim()
  ) {
    errors.cron = '请填写 cron 表达式。'
  }
  return errors
}

function strmOptions(form: LibraryFormState) {
  return {
    metadata_target: form.metadataTarget,
    mirror: form.mirror,
    strm_targets: form.strmTargets,
    url_strategy: form.urlStrategy,
    content_template: form.contentTemplate,
  }
}

function schedulePayload(form: LibraryFormState) {
  return {
    enabled: form.scheduleEnabled,
    mode: form.scheduleMode,
    interval_minutes: Number(form.intervalMinutes) || 60,
    cron: form.scheduleMode === 'cron' ? form.cron.trim() || null : null,
  }
}

export function libraryCreatePayload(
  form: LibraryFormState,
): LibraryCreateDTO {
  return {
    name: form.name.trim(),
    endpoint_id: form.endpointId,
    root_path: form.rootPath.trim(),
    media_type: form.mediaType,
    naming_template_id: form.templateId || null,
    apply_policy: form.policy,
    auto_threshold: Number(form.autoThreshold),
    review_threshold: Number(form.reviewThreshold),
    write_concurrency: Number(form.writeConcurrency),
    strm_options: strmOptions(form),
    schedule: schedulePayload(form),
    enabled: true,
  }
}

export function libraryUpdatePayload(
  form: LibraryFormState,
): LibraryUpdateDTO {
  return {
    name: form.name.trim(),
    root_path: form.rootPath.trim(),
    naming_template_id: form.templateId || null,
    apply_policy: form.policy,
    auto_threshold: Number(form.autoThreshold),
    review_threshold: Number(form.reviewThreshold),
    write_concurrency: Number(form.writeConcurrency),
    strm_options: strmOptions(form),
    schedule: schedulePayload(form),
  }
}
