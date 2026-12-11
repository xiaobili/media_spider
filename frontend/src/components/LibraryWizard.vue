<script setup lang="ts">
import { computed, reactive, shallowRef, watch } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'

import { apiRequest } from '@/api/client'
import { useEndpointsQuery, useSettingsQuery } from '@/api/queries'
import type { LibraryDTO } from '@/api/types'
import EndpointModal from '@/components/EndpointModal.vue'
import Icon from '@/components/Icon.vue'
import PathPicker from '@/components/PathPicker.vue'
import type { PathPickerSource } from '@/lib/pathPicker'
import {
  emptyLibraryForm,
  formFromLibrary,
  libraryCreatePayload,
  libraryUpdatePayload,
  validateLibraryForm,
  type LibraryFormState,
} from '@/lib/libraryForm'
import { useUiStore } from '@/stores/ui'

const props = defineProps<{
  open: boolean
  library?: LibraryDTO | null
}>()

const emit = defineEmits<{ close: []; saved: [library: LibraryDTO] }>()

const ui = useUiStore()
const queryClient = useQueryClient()
const endpointsQuery = useEndpointsQuery()
const settingsQuery = useSettingsQuery()
const endpoints = computed(() => endpointsQuery.data.value?.items ?? [])
const templates = computed(() => settingsQuery.data.value?.templates ?? [])

const steps = ['基本信息', '来源端点', '整理规则', 'STRM 与落点', '调度与确认'] as const
const step = shallowRef(0)
const pending = shallowRef(false)
const endpointModalOpen = shallowRef(false)
const form = reactive<LibraryFormState>(emptyLibraryForm())
const errors = reactive<Record<string, string>>({})
const editing = computed(() => Boolean(props.library))
const STRM_SAMPLE_URL = 'http://mediaspider.local/api/stream/ms_demo_token'
const STRM_PLACEHOLDER = '{{ playback_url }}'
const strmPreview = computed(() =>
  form.contentTemplate.replaceAll('{{ playback_url }}', STRM_SAMPLE_URL),
)
const mirrorEnabled = computed({
  get: () => Boolean(form.mirror),
  set: (enabled: boolean) => {
    form.mirror = enabled ? defaultMirrorTarget() : null
  },
})
const mirrorFallbackHint = computed(() =>
  form.strmEnabled && form.strmTargets.length
    ? '未配置独立镜像目录：NFO / 海报会跟随 STRM 输出目标写入。'
    : '未配置镜像目录：NFO / 海报只会写入源目录。',
)

function endpointSource(endpointId: string): PathPickerSource | null {
  return endpointId ? { kind: 'endpoint', endpointId } : null
}

function isSourceTarget(target: { endpoint_id: string; root_path: string }): boolean {
  return (
    target.endpoint_id === form.endpointId &&
    target.root_path.trim() === form.rootPath
  )
}

function defaultMirrorTarget(): { endpoint_id: string; root_path: string } {
  const strmTarget = form.strmTargets.find((target) => !isSourceTarget(target))
  if (strmTarget) {
    return { endpoint_id: strmTarget.endpoint_id, root_path: strmTarget.root_path }
  }
  return { endpoint_id: form.endpointId, root_path: form.rootPath }
}

function useFirstStrmTargetAsMirror(): void {
  const target = form.strmTargets[0]
  if (!target) return
  form.mirror = { endpoint_id: target.endpoint_id, root_path: target.root_path }
}

function clearErrors(): void {
  for (const key of Object.keys(errors)) delete errors[key]
}

watch(
  () => [props.open, props.library] as const,
  () => {
    if (!props.open) return
    step.value = 0
    clearErrors()
    Object.assign(
      form,
      props.library ? formFromLibrary(props.library) : emptyLibraryForm(),
    )
  },
  { immediate: true },
)

watch(
  endpoints,
  (list) => {
    if (!form.endpointId && list[0]) form.endpointId = list[0].id
  },
  { immediate: true },
)

function validateStep(): boolean {
  clearErrors()
  if (step.value === 0) {
    if (!form.name.trim()) errors.name = '请填写媒体库名称。'
  } else if (step.value === 1) {
    if (!form.endpointId) errors.endpointId = '请选择来源端点。'
    if (!form.rootPath.trim()) errors.rootPath = '请填写根路径。'
    else if (!form.rootPath.startsWith('/')) errors.rootPath = '根路径必须以 / 开头。'
  } else if (step.value === 2) {
    const all = validateLibraryForm(form)
    for (const key of ['autoThreshold', 'reviewThreshold', 'writeConcurrency']) {
      if (all[key]) errors[key] = all[key]
    }
  } else if (step.value === 3) {
    const all = validateLibraryForm(form)
    for (const [key, message] of Object.entries(all)) {
      if (
        key === 'contentTemplate' ||
        key === 'mirror' ||
        key.startsWith('mirror') ||
        key === 'strmTargets' ||
        key.startsWith('strmTargets.')
      ) {
        errors[key] = message
      }
    }
  } else {
    const all = validateLibraryForm(form)
    if (all.cron) errors.cron = all.cron
  }
  return Object.keys(errors).length === 0
}

function next(): void {
  if (!validateStep()) return
  step.value = Math.min(steps.length - 1, step.value + 1)
}

function back(): void {
  step.value = Math.max(0, step.value - 1)
}

function close(): void {
  if (pending.value) return
  emit('close')
}

function chooseType(type: LibraryFormState['mediaType']): void {
  if (editing.value) return
  form.mediaType = type
}

function ensureStrmTarget(): void {
  if (!form.strmEnabled) return
  if (!form.strmTargets.length) {
    form.strmTargets.push({
      endpoint_id: form.endpointId,
      root_path: form.rootPath,
    })
  }
  if (form.metadataTarget !== 'source' && !form.mirror) {
    const target = form.strmTargets.find((entry) => !isSourceTarget(entry))
    if (target) {
      form.mirror = {
        endpoint_id: target.endpoint_id,
        root_path: target.root_path,
      }
    }
  }
}

function addStrmTarget(): void {
  form.strmTargets.push({ endpoint_id: form.endpointId, root_path: '' })
}

function removeStrmTarget(index: number): void {
  form.strmTargets.splice(index, 1)
}

async function save(): Promise<void> {
  clearErrors()
  const all = validateLibraryForm(form)
  if (Object.keys(all).length) {
    Object.assign(errors, all)
    return
  }
  pending.value = true
  try {
    const payload = editing.value && props.library
      ? libraryUpdatePayload(form)
      : libraryCreatePayload(form)
    const library = await apiRequest<LibraryDTO>(
      editing.value && props.library
        ? `/api/libraries/${props.library.id}`
        : '/api/libraries',
      {
        method: editing.value ? 'PATCH' : 'POST',
        body: payload,
      },
    )
    await queryClient.invalidateQueries({ queryKey: ['libraries'] })
    ui.pushToast(editing.value ? '媒体库已更新' : `已创建媒体库「${library.name}」`, 'success')
    emit('saved', library)
    emit('close')
  } catch (cause) {
    errors.form = cause instanceof Error ? cause.message : '保存媒体库失败'
  } finally {
    pending.value = false
  }
}
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="fixed inset-0 z-[84] flex items-center justify-center bg-[rgba(4,6,9,0.72)] p-5 backdrop-blur-[6px] max-sm:items-end max-sm:p-0"
      @click.self="close"
    >
      <section
        class="max-h-[calc(100dvh-40px)] w-[min(760px,100%)] overflow-auto rounded-[18px] border border-white/15 bg-base-200 shadow-2xl max-sm:max-h-[92dvh] max-sm:rounded-b-none"
        role="dialog"
        aria-modal="true"
        aria-labelledby="wizard-title"
      >
        <header class="flex items-center justify-between gap-3 px-5 pb-3 pt-4">
          <h2 id="wizard-title" class="text-lg font-semibold">
            {{ editing ? '编辑媒体库' : '添加媒体库' }}
          </h2>
          <button class="btn btn-ghost btn-sm btn-square" type="button" aria-label="关闭" @click="close">
            <Icon name="close" :size="18" />
          </button>
        </header>

        <div class="flex flex-wrap gap-1.5 px-5 pb-4">
          <span
            v-for="(label, index) in steps"
            :key="label"
            class="rounded-full border px-2 py-0.5 text-[10.5px]"
            :class="index === step ? 'border-primary/40 bg-primary/10 text-[#8fe0ff]' : index < step ? 'border-success/30 text-success' : 'border-white/8 bg-base-300 text-base-content/40'"
          >
            {{ index + 1 }}. {{ label }}
          </span>
        </div>

        <form class="px-5 pb-5" @submit.prevent="step === steps.length - 1 ? save() : next()">
          <div v-if="step === 0" class="grid gap-3">
            <label class="field">
              <span>媒体库名称</span>
              <input v-model="form.name" class="input input-bordered" placeholder="例如：电影库" />
              <span v-if="errors.name" class="field-error">{{ errors.name }}</span>
            </label>
            <div class="field">
              <span>媒体类型</span>
              <div class="grid grid-cols-3 gap-2 max-sm:grid-cols-1">
                <button
                  v-for="type in [
                    { key: 'movie', label: '电影', icon: 'film' },
                    { key: 'tv', label: '电视剧', icon: 'tv' },
                    { key: 'anime', label: '动漫', icon: 'sparkle' },
                  ]"
                  :key="type.key"
                  class="rounded-[10px] border px-2 py-3 text-center text-xs font-semibold"
                  :class="form.mediaType === type.key ? 'border-primary/55 bg-primary/10 text-[#8fe0ff]' : 'border-white/8 bg-base-300 text-base-content/60'"
                  type="button"
                  :disabled="editing"
                  @click="chooseType(type.key as LibraryFormState['mediaType'])"
                >
                  <Icon :name="type.icon" :size="20" class="mx-auto mb-1" />
                  {{ type.label }}
                </button>
              </div>
            </div>
          </div>

          <div v-else-if="step === 1" class="grid gap-3">
            <label class="field">
              <span>来源端点</span>
              <select
                v-model="form.endpointId"
                class="select select-bordered"
                :disabled="editing"
              >
                <option value="" disabled>选择端点</option>
                <option v-for="endpoint in endpoints" :key="endpoint.id" :value="endpoint.id">
                  {{ endpoint.name }} · {{ endpoint.kind }} · {{ endpoint.base_url }}
                </option>
              </select>
              <span v-if="errors.endpointId" class="field-error">{{ errors.endpointId }}</span>
            </label>
            <label class="field">
              <span>根路径</span>
              <PathPicker
                v-model="form.rootPath"
                :source="endpointSource(form.endpointId)"
                placeholder="/Movies"
                aria-label="媒体库根路径"
              />
              <span class="hint">所有条目路径都相对于这个根路径；拒绝 .. 与根外路径。</span>
              <span v-if="errors.rootPath" class="field-error">{{ errors.rootPath }}</span>
            </label>
            <div class="flex justify-end">
              <button class="btn btn-outline btn-sm" type="button" @click="endpointModalOpen = true">
                <Icon name="plus" :size="14" /> 添加端点
              </button>
            </div>
          </div>

          <div v-else-if="step === 2" class="grid grid-cols-2 gap-3 max-sm:grid-cols-1">
            <label class="field">
              <span>执行策略</span>
              <select v-model="form.policy" class="select select-bordered">
                <option value="review_all">全部审核</option>
                <option value="auto">自动应用高置信度</option>
              </select>
            </label>
            <label class="field">
              <span>命名模板</span>
              <select v-model="form.templateId" class="select select-bordered">
                <option value="">默认模板</option>
                <option v-for="template in templates" :key="template.id" :value="template.id">
                  {{ template.name }} · {{ template.media_type }}
                </option>
              </select>
            </label>
            <label class="field">
              <span>自动应用阈值</span>
              <input v-model="form.autoThreshold" class="input input-bordered" inputmode="numeric" />
              <span v-if="errors.autoThreshold" class="field-error">{{ errors.autoThreshold }}</span>
            </label>
            <label class="field">
              <span>审核阈值</span>
              <input v-model="form.reviewThreshold" class="input input-bordered" inputmode="numeric" />
              <span v-if="errors.reviewThreshold" class="field-error">{{ errors.reviewThreshold }}</span>
            </label>
            <label class="field">
              <span>写并发数</span>
              <input v-model="form.writeConcurrency" class="input input-bordered" inputmode="numeric" />
              <span class="hint">默认 4，范围 1–16；按条目并发，条目内保序。</span>
              <span v-if="errors.writeConcurrency" class="field-error">{{ errors.writeConcurrency }}</span>
            </label>
            <label class="field">
              <span>元数据落点</span>
              <select v-model="form.metadataTarget" class="select select-bordered">
                <option value="source">源目录</option>
                <option value="mirror">镜像目录</option>
                <option value="both">两者</option>
              </select>
              <span class="hint">
                镜像 / 两者会在下一步配置镜像目录；未单独配置时 NFO / 海报跟随 STRM 输出目标。
              </span>
            </label>
          </div>

          <div v-else-if="step === 3" class="grid gap-3">
            <div class="rounded-xl border border-white/8 bg-base-300 p-3">
              <label class="flex items-start justify-between gap-3">
                <span class="min-w-0">
                  <span class="block text-xs font-semibold text-base-content/80">生成 STRM 文件</span>
                  <span class="hint block">
                    为每个电影 / 单集写入一个 .strm，让 Emby / Jellyfin 直接播放 OpenList 内容。
                    未配置输出目标时不会生成 STRM。
                  </span>
                </span>
                <input
                  v-model="form.strmEnabled"
                  type="checkbox"
                  class="toggle toggle-primary toggle-sm"
                  aria-label="生成 STRM 文件"
                  @change="ensureStrmTarget"
                />
              </label>
            </div>

            <template v-if="form.strmEnabled">
              <div class="field">
                <span>输出目标</span>
                <div
                  v-for="(target, index) in form.strmTargets"
                  :key="index"
                  class="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] items-start gap-2 max-sm:grid-cols-1"
                >
                  <select
                    v-model="target.endpoint_id"
                    class="select select-bordered"
                    :aria-label="`STRM 输出目标 ${index + 1} 的端点`"
                  >
                    <option value="" disabled>选择端点</option>
                    <option v-for="endpoint in endpoints" :key="endpoint.id" :value="endpoint.id">
                      {{ endpoint.name }} · {{ endpoint.kind }}
                    </option>
                  </select>
                  <div>
                    <PathPicker
                      v-model="target.root_path"
                      :source="endpointSource(target.endpoint_id)"
                      placeholder="/STRM/Movies"
                      :aria-label="`STRM 输出目标 ${index + 1} 的根路径`"
                    />
                    <span
                      v-if="errors[`strmTargets.${index}.endpointId`]"
                      class="field-error"
                    >
                      {{ errors[`strmTargets.${index}.endpointId`] }}
                    </span>
                    <span
                      v-if="errors[`strmTargets.${index}.rootPath`]"
                      class="field-error"
                    >
                      {{ errors[`strmTargets.${index}.rootPath`] }}
                    </span>
                  </div>
                  <button
                    class="btn btn-ghost btn-sm btn-square text-error"
                    type="button"
                    aria-label="移除输出目标"
                    @click="removeStrmTarget(index)"
                  >
                    <Icon name="trash" :size="15" />
                  </button>
                </div>
                <span v-if="errors.strmTargets" class="field-error">{{ errors.strmTargets }}</span>
                <span class="hint">STRM 文件名沿用视频命名，内容写入所选端点的根路径下。</span>
                <div>
                  <button class="btn btn-outline btn-sm" type="button" @click="addStrmTarget">
                    <Icon name="plus" :size="14" /> 添加输出目标
                  </button>
                </div>
              </div>

              <div class="grid grid-cols-2 gap-3 max-sm:grid-cols-1">
                <label class="field">
                  <span>播放地址策略</span>
                  <select v-model="form.urlStrategy" class="select select-bordered">
                    <option value="resolver">resolver · 固定重定向（推荐）</option>
                    <option value="direct">direct · 端点直链</option>
                  </select>
                  <span class="hint">
                    resolver 写入本服务固定地址，播放时再 302 到当前播放链接；
                    需要配置 MEDIASPIDER_PUBLIC_BASE_URL，否则回退为相对地址。
                  </span>
                </label>
                <label class="field">
                  <span>内容模板</span>
                  <textarea
                    v-model="form.contentTemplate"
                    class="textarea textarea-bordered mono min-h-24"
                    rows="3"
                    aria-label="STRM 内容模板"
                  ></textarea>
                  <span class="hint">必须包含 {{ STRM_PLACEHOLDER }} 占位符。</span>
                  <span v-if="errors.contentTemplate" class="field-error">{{ errors.contentTemplate }}</span>
                </label>
              </div>

              <div class="rounded-xl border border-white/8 bg-base-300 p-3">
                <span class="text-[10.5px] font-semibold uppercase tracking-[0.06em] text-base-content/40">
                  内容预览
                </span>
                <pre class="mono mt-1.5 whitespace-pre-wrap break-all text-[11.5px] text-base-content/60">{{ strmPreview }}</pre>
              </div>
            </template>

            <div
              v-if="form.metadataTarget !== 'source'"
              class="grid gap-2.5 rounded-xl border border-white/8 bg-base-300 p-3"
            >
              <label class="flex items-start justify-between gap-3">
                <span class="min-w-0">
                  <span class="block text-xs font-semibold text-base-content/80">元数据镜像目录</span>
                  <span class="hint block">
                    NFO / 海报写入镜像目录。Emby 指向 STRM 目录时建议开启，或直接使用 STRM 目标。
                  </span>
                </span>
                <input
                  v-model="mirrorEnabled"
                  type="checkbox"
                  class="toggle toggle-primary toggle-sm"
                  aria-label="写入元数据镜像目录"
                />
              </label>

              <template v-if="form.mirror">
                <div class="grid grid-cols-2 gap-2 max-sm:grid-cols-1">
                  <select
                    v-model="form.mirror.endpoint_id"
                    class="select select-bordered"
                    aria-label="元数据镜像端点"
                  >
                    <option value="" disabled>选择端点</option>
                    <option v-for="endpoint in endpoints" :key="endpoint.id" :value="endpoint.id">
                      {{ endpoint.name }} · {{ endpoint.kind }}
                    </option>
                  </select>
                  <PathPicker
                    v-model="form.mirror.root_path"
                    :source="endpointSource(form.mirror.endpoint_id)"
                    placeholder="/Mirror/Movies"
                    aria-label="元数据镜像根路径"
                  />
                </div>
                <span v-if="errors.mirrorEndpointId" class="field-error">{{ errors.mirrorEndpointId }}</span>
                <span v-if="errors.mirrorRootPath" class="field-error">{{ errors.mirrorRootPath }}</span>
                <div>
                  <button
                    class="btn btn-outline btn-sm"
                    type="button"
                    :disabled="!form.strmTargets.length"
                    @click="useFirstStrmTargetAsMirror"
                  >
                    <Icon name="copy" :size="14" /> 使用第一个 STRM 目标
                  </button>
                </div>
              </template>
              <span v-else-if="errors.mirror" class="field-error">{{ errors.mirror }}</span>
              <span v-else class="hint">{{ mirrorFallbackHint }}</span>
            </div>
          </div>

          <div v-else class="grid gap-3">
            <div class="grid grid-cols-2 gap-3 max-sm:grid-cols-1">
              <label class="field">
                <span>调度</span>
                <div class="flex h-9 items-center">
                  <input
                    v-model="form.scheduleEnabled"
                    type="checkbox"
                    class="toggle toggle-primary toggle-sm"
                    aria-label="启用调度"
                  />
                  <span class="ml-2 text-xs text-base-content/60">
                    {{ form.scheduleEnabled ? '已开启' : '关闭' }}
                  </span>
                </div>
              </label>
              <label class="field">
                <span>模式</span>
                <select v-model="form.scheduleMode" class="select select-bordered" :disabled="!form.scheduleEnabled">
                  <option value="interval">间隔</option>
                  <option value="cron">定时</option>
                </select>
              </label>
              <label v-if="form.scheduleMode === 'interval'" class="field">
                <span>间隔（分钟）</span>
                <input v-model="form.intervalMinutes" class="input input-bordered" inputmode="numeric" :disabled="!form.scheduleEnabled" />
              </label>
              <label v-else class="field">
                <span>Cron</span>
                <input v-model="form.cron" class="input input-bordered mono" placeholder="0 3 * * *" :disabled="!form.scheduleEnabled" />
                <span v-if="errors.cron" class="field-error">{{ errors.cron }}</span>
              </label>
            </div>

            <div class="rounded-xl border border-white/8 bg-base-300 p-3">
              <dl class="grid grid-cols-[100px_1fr] gap-x-3 gap-y-1.5 text-xs">
                <dt class="text-base-content/40">名称</dt><dd>{{ form.name || '未命名媒体库' }}</dd>
                <dt class="text-base-content/40">类型</dt><dd>{{ { movie: '电影', tv: '电视剧', anime: '动漫' }[form.mediaType] }}</dd>
                <dt class="text-base-content/40">端点</dt><dd>{{ endpoints.find((entry) => entry.id === form.endpointId)?.name ?? '—' }}</dd>
                <dt class="text-base-content/40">根路径</dt><dd class="mono">{{ form.rootPath }}</dd>
                <dt class="text-base-content/40">策略</dt><dd>{{ form.policy === 'auto' ? `自动应用 ≥ ${form.autoThreshold}` : '全部审核' }}</dd>
                <dt class="text-base-content/40">写并发</dt><dd>{{ form.writeConcurrency || '4' }}</dd>
                <dt class="text-base-content/40">元数据</dt><dd>{{ { source: '源目录', mirror: '镜像目录', both: '源 + 镜像' }[form.metadataTarget] }}{{ form.mirror ? ' · 已配置镜像' : '' }}</dd>
                <dt class="text-base-content/40">STRM</dt><dd>{{ form.strmEnabled ? `${form.strmTargets.length} 个输出目标 · ${form.urlStrategy}` : '不生成' }}</dd>
              </dl>
            </div>
          </div>

          <p v-if="errors.form" class="mt-3 rounded-lg border border-error/30 bg-error/10 px-3 py-2 text-xs text-error" role="alert">
            {{ errors.form }}
          </p>

          <div class="mt-4 flex flex-wrap justify-end gap-2">
            <button v-if="step > 0" class="btn btn-ghost" type="button" @click="back">上一步</button>
            <button class="btn btn-ghost" type="button" @click="close">取消</button>
            <button class="btn btn-primary" type="submit" :disabled="pending">
              <span v-if="pending" class="loading loading-spinner loading-xs"></span>
              {{ step === steps.length - 1 ? (editing ? '保存媒体库' : '创建媒体库') : '下一步' }}
            </button>
          </div>
        </form>
      </section>
    </div>
  </Teleport>

  <EndpointModal
    :open="endpointModalOpen"
    @close="endpointModalOpen = false"
    @created="form.endpointId = $event.id"
  />
</template>

<style scoped>
.field {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 5px;
}

.field > span:first-child {
  font-size: 11.5px;
  font-weight: 600;
  color: rgba(242, 245, 249, 0.7);
}

.hint {
  font-size: 10.5px;
  color: rgba(242, 245, 249, 0.4);
}

.field-error {
  font-size: 11px;
  color: #ff9b9b;
}
</style>
