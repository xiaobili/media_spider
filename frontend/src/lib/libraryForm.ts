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
  strmEnabled: boolean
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
    strmEnabled: false,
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
    mirror: library.strm_options.mirror
      ? { ...library.strm_options.mirror }
      : null,
    strmEnabled: (library.strm_options.strm_targets ?? []).length > 0,
    strmTargets: (library.strm_options.strm_targets ?? []).map((target) => ({
      ...target,
    })),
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

  if (form.metadataTarget === 'mirror' && !form.mirror) {
    errors.mirror = '元数据落点选择了镜像目录，请配置镜像端点与根路径。'
  }
  if (form.mirror) {
    if (!form.mirror.endpoint_id) {
      errors.mirrorEndpointId = '请选择镜像端点。'
    }
    const mirrorRoot = form.mirror.root_path.trim()
    if (!mirrorRoot) {
      errors.mirrorRootPath = '请填写镜像根路径。'
    } else if (!mirrorRoot.startsWith('/')) {
      errors.mirrorRootPath = '镜像根路径必须以 / 开头。'
    }
  }

  if (form.strmEnabled) {
    if (!form.strmTargets.length) {
      errors.strmTargets = '请至少添加一个 STRM 输出目标。'
    }
    form.strmTargets.forEach((target, index) => {
      if (!target.endpoint_id) {
        errors[`strmTargets.${index}.endpointId`] = '请选择 STRM 输出端点。'
      }
      if (!target.root_path.trim()) {
        errors[`strmTargets.${index}.rootPath`] = '请填写 STRM 输出根路径。'
      } else if (!target.root_path.trim().startsWith('/')) {
        errors[`strmTargets.${index}.rootPath`] = 'STRM 根路径必须以 / 开头。'
      }
    })
    if (!form.contentTemplate.trim()) {
      errors.contentTemplate = '请填写 STRM 内容模板。'
    } else if (!form.contentTemplate.includes('{{ playback_url }}')) {
      errors.contentTemplate =
        '内容模板必须包含 {{ playback_url }} 占位符，否则播放器无法获得地址。'
    }
  }

  return errors
}

function strmOptions(form: LibraryFormState) {
  return {
    metadata_target: form.metadataTarget,
    mirror: form.mirror
      ? {
          endpoint_id: form.mirror.endpoint_id,
          root_path: form.mirror.root_path.trim(),
        }
      : null,
    strm_targets: form.strmEnabled
      ? form.strmTargets.map((target) => ({
          endpoint_id: target.endpoint_id,
          root_path: target.root_path.trim(),
        }))
      : [],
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
