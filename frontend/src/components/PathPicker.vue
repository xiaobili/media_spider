<script setup lang="ts">
import { computed, nextTick, shallowRef, watch } from 'vue'

import type { PathBrowseDTO, PathEntryDTO } from '@/api/types'
import Icon from '@/components/Icon.vue'
import {
  browsePath,
  createHostDirectory,
  type PathPickerSource,
} from '@/lib/pathPicker'

const props = withDefaults(
  defineProps<{
    modelValue: string
    source: PathPickerSource | null
    placeholder?: string
    ariaLabel?: string
    disabled?: boolean
  }>(),
  {
    placeholder: '选择路径',
    ariaLabel: '选择路径',
    disabled: false,
  },
)

const emit = defineEmits<{ 'update:modelValue': [value: string] }>()

const open = shallowRef(false)
const current = shallowRef('/')
const listing = shallowRef<PathBrowseDTO | null>(null)
const loading = shallowRef(false)
const error = shallowRef<string | null>(null)
const creatingFolder = shallowRef(false)
const creatingBusy = shallowRef(false)
const newFolderName = shallowRef('')
const createError = shallowRef<string | null>(null)
const nameInput = shallowRef<HTMLInputElement | null>(null)
let requestToken = 0

const canOpen = computed(() => !props.disabled && props.source !== null)
const canCreateFolder = computed(
  () => !props.disabled && props.source?.kind === 'host',
)
const displayValue = computed(() => props.modelValue?.trim() ?? '')
const sourceKey = computed(() => {
  const source = props.source
  if (!source) return ''
  if (source.kind === 'endpoint') return `endpoint:${source.endpointId}`
  if (source.kind === 'draft') {
    return `draft:${source.endpointKind}:${source.baseUrl}:${JSON.stringify(source.credentials ?? null)}`
  }
  return 'host'
})
const parentPath = computed(() =>
  listing.value ? listing.value.parent : parentOf(current.value),
)
const hasPrevPage = computed(() => (listing.value?.page ?? 1) > 1)
const hasNextPage = computed(() => {
  const value = listing.value
  return value ? value.page * value.page_size < value.total : false
})
const totalLabel = computed(() => {
  const value = listing.value
  if (!value || value.total <= value.page_size) return ''
  return `第 ${value.page} 页 · 共 ${value.total} 项`
})

function parentOf(path: string): string | null {
  if (!path || path === '/') return null
  const trimmed = path.endsWith('/') ? path.slice(0, -1) : path
  const index = trimmed.lastIndexOf('/')
  return index <= 0 ? '/' : trimmed.slice(0, index)
}

async function load(path: string, page = 1): Promise<void> {
  const source = props.source
  if (!source) return
  const token = ++requestToken
  loading.value = true
  error.value = null
  try {
    const result = await browsePath(source, path || '/', page)
    if (token !== requestToken) return
    listing.value = result
    current.value = result.path
  } catch (cause) {
    if (token !== requestToken) return
    listing.value = null
    current.value = path || '/'
    error.value = cause instanceof Error ? cause.message : '读取目录失败'
  } finally {
    if (token === requestToken) loading.value = false
  }
}

function openPicker(): void {
  if (!canOpen.value) return
  cancelCreate()
  open.value = true
  void load(displayValue.value || '/', 1)
}

function close(): void {
  cancelCreate()
  open.value = false
  listing.value = null
  error.value = null
}

function enter(entry: PathEntryDTO): void {
  cancelCreate()
  void load(entry.path, 1)
}

function up(): void {
  cancelCreate()
  const parent = parentPath.value
  if (parent !== null) void load(parent, 1)
}

function goToPage(page: number): void {
  cancelCreate()
  void load(current.value, page)
}

function confirmSelection(): void {
  emit('update:modelValue', current.value)
  close()
}

function startCreate(): void {
  if (!canCreateFolder.value) return
  creatingFolder.value = true
  creatingBusy.value = false
  newFolderName.value = ''
  createError.value = null
  void nextTick(() => nameInput.value?.focus())
}

function cancelCreate(): void {
  creatingFolder.value = false
  creatingBusy.value = false
  newFolderName.value = ''
  createError.value = null
}

function validateFolderName(name: string): string | null {
  if (!name) return '请输入文件夹名称'
  if (name === '.' || name === '..') return '名称不能是 . 或 ..'
  if (name.includes('/') || name.includes('\\') || name.includes('\x00')) {
    return '名称不能包含 /、\\ 或空字符'
  }
  return null
}

async function submitCreate(): Promise<void> {
  if (creatingBusy.value) return
  const name = newFolderName.value.trim()
  const message = validateFolderName(name)
  if (message) {
    createError.value = message
    return
  }
  const target = current.value === '/' ? `/${name}` : `${current.value}/${name}`
  creatingBusy.value = true
  createError.value = null
  try {
    const created = await createHostDirectory(target)
    creatingFolder.value = false
    newFolderName.value = ''
    await load(created.path, 1)
  } catch (cause) {
    createError.value = cause instanceof Error ? cause.message : '创建文件夹失败'
  } finally {
    creatingBusy.value = false
  }
}

watch(sourceKey, () => {
  cancelCreate()
  if (open.value) void load(displayValue.value || current.value || '/', 1)
})
</script>

<template>
  <button
    type="button"
    class="input input-bordered flex w-full cursor-pointer items-center gap-2 text-left"
    :class="{ 'cursor-not-allowed opacity-60': !canOpen }"
    :disabled="!canOpen"
    :aria-label="ariaLabel"
    :title="displayValue || placeholder"
    @click="openPicker"
  >
    <Icon name="folder" :size="14" class="shrink-0 text-base-content/40" />
    <span
      class="mono min-w-0 flex-1 truncate"
      :class="displayValue ? '' : 'text-base-content/35'"
    >
      {{ displayValue || placeholder }}
    </span>
    <Icon name="chevronDown" :size="14" class="shrink-0 text-base-content/40" />
  </button>

  <Teleport to="body">
    <div
      v-if="open"
      class="fixed inset-0 z-[86] flex items-center justify-center bg-[rgba(4,6,9,0.72)] p-5 backdrop-blur-[6px] max-sm:items-end max-sm:p-0"
      @click.self="close"
    >
      <section
        class="flex max-h-[calc(100dvh-40px)] w-[min(560px,100%)] flex-col rounded-[18px] border border-white/15 bg-base-200 shadow-2xl max-sm:max-h-[92dvh] max-sm:rounded-b-none"
        role="dialog"
        aria-modal="true"
        aria-labelledby="path-picker-title"
      >
        <header class="flex items-center justify-between gap-3 px-5 pb-3 pt-4">
          <div class="min-w-0">
            <h2 id="path-picker-title" class="text-lg font-semibold">选择路径</h2>
            <p class="text-[10.5px] text-base-content/40">只能选择目录，点击文件夹进入下一级。</p>
          </div>
          <button
            class="btn btn-ghost btn-sm btn-square"
            type="button"
            aria-label="关闭路径选择器"
            @click="close"
          >
            <Icon name="close" :size="18" />
          </button>
        </header>

        <div class="flex items-center gap-2 px-5 pb-3">
          <button
            class="btn btn-ghost btn-sm btn-square shrink-0"
            type="button"
            aria-label="上一级"
            :disabled="parentPath === null || loading"
            @click="up"
          >
            <Icon name="arrowLeft" :size="15" />
          </button>
          <span
            class="mono min-w-0 flex-1 truncate rounded-lg border border-white/10 bg-base-300 px-2.5 py-1.5 text-xs"
            aria-live="polite"
          >
            {{ current }}
          </span>
          <button
            v-if="canCreateFolder"
            class="btn btn-ghost btn-sm shrink-0"
            type="button"
            :disabled="loading || creatingFolder"
            @click="startCreate"
          >
            <Icon name="plus" :size="14" />
            新建文件夹
          </button>
        </div>

        <form
          v-if="creatingFolder"
          class="flex flex-wrap items-center gap-2 px-5 pb-3"
          @submit.prevent="submitCreate"
        >
          <input
            ref="nameInput"
            v-model="newFolderName"
            class="input input-bordered input-sm min-w-0 flex-1"
            aria-label="新文件夹名称"
            placeholder="新文件夹名称"
            autocomplete="off"
            @keydown.esc.prevent="cancelCreate"
          />
          <button class="btn btn-primary btn-sm" type="submit" :disabled="creatingBusy">
            <span v-if="creatingBusy" class="loading loading-spinner loading-xs"></span>
            创建
          </button>
          <button
            class="btn btn-ghost btn-sm"
            type="button"
            :disabled="creatingBusy"
            @click="cancelCreate"
          >
            取消
          </button>
          <p v-if="createError" class="w-full text-xs text-error" role="alert">
            {{ createError }}
          </p>
        </form>

        <div class="mx-5 min-h-[220px] flex-1 overflow-auto rounded-xl border border-white/8 bg-base-300">
          <p v-if="loading" class="px-4 py-5 text-xs text-base-content/50">正在读取目录…</p>
          <p v-else-if="error" class="px-4 py-5 text-xs text-error" role="alert">{{ error }}</p>
          <p v-else-if="!listing?.entries.length" class="px-4 py-5 text-xs text-base-content/40">
            该目录下没有子目录
          </p>
          <template v-else>
            <button
              v-for="entry in listing.entries"
              :key="entry.path"
              class="flex w-full items-center gap-2 px-3 py-2 text-left text-xs hover:bg-base-100/60"
              type="button"
              @click="enter(entry)"
            >
              <Icon name="folder" :size="14" class="shrink-0 text-base-content/40" />
              <span class="min-w-0 flex-1 truncate">{{ entry.name }}</span>
              <Icon name="chevronRight" :size="14" class="shrink-0 text-base-content/30" />
            </button>
          </template>
        </div>

        <div
          v-if="totalLabel"
          class="flex items-center justify-between gap-2 px-5 pt-2.5 text-[10.5px] text-base-content/40"
        >
          <span>{{ totalLabel }}</span>
          <span class="flex gap-1.5">
            <button
              class="btn btn-ghost btn-xs"
              type="button"
              :disabled="!hasPrevPage || loading"
              @click="goToPage((listing?.page ?? 1) - 1)"
            >
              上一页
            </button>
            <button
              class="btn btn-ghost btn-xs"
              type="button"
              :disabled="!hasNextPage || loading"
              @click="goToPage((listing?.page ?? 1) + 1)"
            >
              下一页
            </button>
          </span>
        </div>

        <footer class="flex flex-wrap justify-end gap-2 px-5 pb-5 pt-3">
          <button class="btn btn-ghost" type="button" @click="close">取消</button>
          <button
            class="btn btn-primary"
            type="button"
            :disabled="loading || Boolean(error)"
            @click="confirmSelection"
          >
            选择当前目录
          </button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>
