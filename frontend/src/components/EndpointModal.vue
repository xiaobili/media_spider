<script setup lang="ts">
import { computed, reactive, shallowRef } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'

import { apiRequest } from '@/api/client'
import type { EndpointCreateDTO, EndpointDTO } from '@/api/types'
import Icon from '@/components/Icon.vue'
import PathPicker from '@/components/PathPicker.vue'
import type { PathPickerSource } from '@/lib/pathPicker'
import { useUiStore } from '@/stores/ui'

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{ close: []; created: [endpoint: EndpointDTO] }>()

const ui = useUiStore()
const queryClient = useQueryClient()
const pending = shallowRef(false)
const error = shallowRef<string | null>(null)
const form = reactive({
  name: '',
  kind: 'openlist' as 'openlist' | 'local',
  baseUrl: '',
  rootPath: '/',
  token: '',
})

const hostSource: PathPickerSource = { kind: 'host' }

const rootSource = computed<PathPickerSource | null>(() => {
  const baseUrl = form.baseUrl.trim()
  if (!baseUrl) return null
  const credentials: Record<string, string> = {}
  if (form.kind === 'openlist' && form.token.trim()) {
    credentials.token = form.token.trim()
  }
  return {
    kind: 'draft',
    endpointKind: form.kind,
    baseUrl,
    credentials: Object.keys(credentials).length ? credentials : null,
  }
})

function reset(): void {
  form.name = ''
  form.kind = 'openlist'
  form.baseUrl = ''
  form.rootPath = '/'
  form.token = ''
  error.value = null
}

async function submit(): Promise<void> {
  error.value = null
  if (!form.name.trim()) {
    error.value = '请填写端点名称。'
    return
  }
  if (!form.baseUrl.trim()) {
    error.value = form.kind === 'local' ? '请填写本地挂载路径。' : '请填写 OpenList 地址。'
    return
  }
  pending.value = true
  try {
    const credentials: Record<string, string> = {}
    if (form.kind === 'openlist' && form.token.trim()) {
      credentials.token = form.token.trim()
    }
    const payload: EndpointCreateDTO = {
      name: form.name.trim(),
      kind: form.kind,
      base_url: form.baseUrl.trim(),
      root_path: form.rootPath.trim() || '/',
      credentials: Object.keys(credentials).length ? credentials : null,
      enabled: true,
    }
    const endpoint = await apiRequest<EndpointDTO>('/api/endpoints', {
      method: 'POST',
      body: payload,
    })
    await queryClient.invalidateQueries({ queryKey: ['endpoints'] })
    ui.pushToast(`已添加端点「${endpoint.name}」`, 'success')
    emit('created', endpoint)
    reset()
    emit('close')
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '添加端点失败'
  } finally {
    pending.value = false
  }
}

function close(): void {
  if (pending.value) return
  emit('close')
}
</script>

<template>
  <Teleport to="body">
    <div
      v-if="props.open"
      class="fixed inset-0 z-[85] flex items-center justify-center bg-[rgba(4,6,9,0.72)] p-5 backdrop-blur-[6px]"
      @click.self="close"
    >
      <section
        class="w-[min(560px,100%)] rounded-[18px] border border-white/15 bg-base-200 shadow-2xl"
        role="dialog"
        aria-modal="true"
        aria-labelledby="endpoint-modal-title"
      >
        <header class="flex items-center justify-between gap-3 px-5 pb-3 pt-4">
          <h2 id="endpoint-modal-title" class="text-lg font-semibold">添加端点</h2>
          <button class="btn btn-ghost btn-sm btn-square" type="button" aria-label="关闭" @click="close">
            <Icon name="close" :size="18" />
          </button>
        </header>
        <form class="grid gap-3 px-5 pb-5" @submit.prevent="submit">
          <label class="field">
            <span>名称</span>
            <input v-model="form.name" class="input input-bordered" placeholder="例如：家庭 OpenList" />
          </label>
          <div class="grid grid-cols-2 gap-3 max-sm:grid-cols-1">
            <label class="field">
              <span>类型</span>
              <select v-model="form.kind" class="select select-bordered">
                <option value="openlist">OpenList</option>
                <option value="local">Local</option>
              </select>
            </label>
            <label class="field">
              <span>地址 / 根目录</span>
              <PathPicker
                v-if="form.kind === 'local'"
                v-model="form.baseUrl"
                :source="hostSource"
                placeholder="/media"
                aria-label="本地挂载路径"
              />
              <input
                v-else
                v-model="form.baseUrl"
                class="input input-bordered"
                placeholder="http://192.168.1.8:5244"
              />
            </label>
          </div>
          <label v-if="form.kind === 'openlist'" class="field">
            <span>凭据</span>
            <input
              v-model="form.token"
              class="input input-bordered"
              type="password"
              placeholder="Token"
            />
            <span class="hint">保存后只显示“已配置”，不回显明文。</span>
          </label>
          <label class="field">
            <span>根路径</span>
            <PathPicker
              v-model="form.rootPath"
              :source="rootSource"
              placeholder="/"
              aria-label="端点根路径"
            />
            <span class="hint">
              从端点存储中选择目录{{ form.kind === 'local' ? '' : '；填写 Token 后即可浏览 OpenList' }}。
            </span>
          </label>

          <p v-if="error" class="rounded-lg border border-error/30 bg-error/10 px-3 py-2 text-xs text-error" role="alert">
            {{ error }}
          </p>

          <div class="flex flex-wrap justify-end gap-2 pt-1">
            <button class="btn btn-ghost" type="button" @click="close">取消</button>
            <button class="btn btn-primary" type="submit" :disabled="pending">
              <span v-if="pending" class="loading loading-spinner loading-xs"></span>
              添加并测试
            </button>
          </div>
        </form>
      </section>
    </div>
  </Teleport>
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
</style>
