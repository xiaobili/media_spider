<script setup lang="ts">
import { computed, reactive, shallowRef, watch } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'

import { apiRequest } from '@/api/client'
import { useLibrariesQuery, useSettingsQuery } from '@/api/queries'
import type { EmbyLibraryMappingDTO, EmbyPathMappingDTO } from '@/api/types'
import Icon from '@/components/Icon.vue'
import { embyUpdatePayload } from '@/lib/settings'
import { useUiStore } from '@/stores/ui'

const ui = useUiStore()
const queryClient = useQueryClient()
const settingsQuery = useSettingsQuery()
const librariesQuery = useLibrariesQuery()
const libraries = computed(() => librariesQuery.data.value?.items ?? [])
const emby = computed(() => settingsQuery.data.value?.emby ?? null)
const pending = shallowRef(false)

const form = reactive({
  baseUrl: '',
  apiKey: '',
  clearKey: false,
  mappings: [] as EmbyLibraryMappingDTO[],
  pathMappings: [] as EmbyPathMappingDTO[],
})

watch(
  emby,
  (value) => {
    if (!value) return
    form.baseUrl = value.base_url ?? ''
    form.mappings = value.library_mappings.map((mapping) => ({ ...mapping }))
    form.pathMappings = value.path_mappings.map((mapping) => ({ ...mapping }))
    form.apiKey = ''
    form.clearKey = false
  },
  { immediate: true },
)

function addMapping(): void {
  form.mappings = [
    ...form.mappings,
    {
      library_id: libraries.value[0]?.id ?? '',
      emby_library: '',
      emby_item_id: null,
    },
  ]
}

function removeMapping(index: number): void {
  form.mappings = form.mappings.filter((_mapping, current) => current !== index)
}

function addPathMapping(): void {
  form.pathMappings = [
    ...form.pathMappings,
    { source_prefix: '', target_prefix: '' },
  ]
}

function removePathMapping(index: number): void {
  form.pathMappings = form.pathMappings.filter(
    (_mapping, current) => current !== index,
  )
}

async function save(): Promise<void> {
  pending.value = true
  try {
    await apiRequest('/api/settings/emby', {
      method: 'PUT',
      body: embyUpdatePayload({
        baseUrl: form.baseUrl,
        apiKey: form.apiKey,
        clearKey: form.clearKey,
        mappings: form.mappings,
        pathMappings: form.pathMappings,
      }),
    })
    await queryClient.invalidateQueries({ queryKey: ['settings'] })
    ui.pushToast('Emby 设置已保存', 'success')
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '保存 Emby 设置失败', 'danger')
  } finally {
    pending.value = false
  }
}

async function test(): Promise<void> {
  try {
    const result = await apiRequest<{ ok: boolean; message?: string | null }>(
      '/api/settings/emby/test',
      { method: 'POST' },
    )
    ui.pushToast(
      result.ok ? (result.message ?? 'Emby 连接成功') : (result.message ?? 'Emby 连接失败'),
      result.ok ? 'success' : 'danger',
    )
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '测试失败', 'danger')
  }
}
</script>

<template>
  <section class="rounded-xl border border-white/8 bg-base-200 p-5">
    <div class="mb-4 flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 class="text-lg font-semibold">Emby / Jellyfin</h2>
        <p class="text-xs text-base-content/40">
          应用成功后对剧集所在媒体库执行「扫描新的和有修改的文件」；无法定位库时上报变更路径，最后才全库扫描。失败只记录告警，不影响应用结果。
        </p>
      </div>
      <button class="btn btn-primary btn-sm" type="button" :disabled="pending" @click="save">
        <span v-if="pending" class="loading loading-spinner loading-xs"></span> 保存
      </button>
    </div>

    <div class="grid grid-cols-2 gap-3 max-sm:grid-cols-1">
      <label class="field col-span-2">
        <span>服务地址</span>
        <input v-model="form.baseUrl" class="input input-bordered" placeholder="http://192.168.1.10:8096" />
      </label>
      <label class="field">
        <span>API Key</span>
        <input
          v-model="form.apiKey"
          class="input input-bordered"
          type="password"
          :placeholder="emby?.api_key_configured ? `已配置 ${emby.api_key_masked ?? ''} · 留空保持不变` : '未配置'"
        />
      </label>
      <div class="field">
        <span>密钥操作</span>
        <button
          class="btn btn-outline btn-sm"
          type="button"
          @click="form.clearKey = !form.clearKey"
        >
          {{ form.clearKey ? '取消清除' : '清除已保存密钥' }}
        </button>
        <span v-if="form.clearKey" class="hint text-warning">保存后将清除 API Key。</span>
      </div>
    </div>

    <div class="mt-4">
      <div class="mb-2 flex items-center justify-between gap-3">
        <h3 class="text-xs font-semibold">媒体库映射</h3>
        <button class="btn btn-outline btn-sm" type="button" @click="addMapping">
          <Icon name="plus" :size="14" /> 添加映射
        </button>
      </div>
      <div class="flex flex-col gap-2">
        <div
          v-for="(mapping, index) in form.mappings"
          :key="index"
          class="grid grid-cols-[1fr_1fr_1fr_auto] gap-2 rounded-lg border border-white/8 bg-base-300 p-2 max-sm:grid-cols-1"
        >
          <select v-model="mapping.library_id" class="select select-sm select-bordered">
            <option value="" disabled>选择媒体库</option>
            <option v-for="library in libraries" :key="library.id" :value="library.id">
              {{ library.name }}
            </option>
          </select>
          <input v-model="mapping.emby_library" class="input input-sm input-bordered" placeholder="Emby 库名" />
          <input v-model="mapping.emby_item_id" class="input input-sm input-bordered mono" placeholder="ItemId（可选，留空自动解析）" />
          <button class="btn btn-ghost btn-sm text-error" type="button" aria-label="移除映射" @click="removeMapping(index)">
            <Icon name="trash" :size="15" />
          </button>
        </div>
        <p v-if="!form.mappings.length" class="rounded-lg border border-dashed border-white/10 px-3 py-4 text-center text-[11px] text-base-content/40">
          还没有映射；保存时留空表示不对任何库刷新。
        </p>
      </div>
    </div>

    <div class="mt-4">
      <div class="mb-2 flex items-center justify-between gap-3">
        <div>
          <h3 class="text-xs font-semibold">路径映射（可选）</h3>
          <p class="text-[11px] text-base-content/40">
            当本服务与 Jellyfin 挂载路径不同时，把本服务的路径前缀替换为 Jellyfin 看到的路径前缀。
          </p>
        </div>
        <button class="btn btn-outline btn-sm" type="button" @click="addPathMapping">
          <Icon name="plus" :size="14" /> 添加映射
        </button>
      </div>
      <div class="flex flex-col gap-2">
        <div
          v-for="(mapping, index) in form.pathMappings"
          :key="index"
          class="grid grid-cols-[1fr_1fr_auto] gap-2 rounded-lg border border-white/8 bg-base-300 p-2 max-sm:grid-cols-1"
        >
          <input v-model="mapping.source_prefix" class="input input-sm input-bordered mono" placeholder="本服务路径前缀，如 /mnt/media" />
          <input v-model="mapping.target_prefix" class="input input-sm input-bordered mono" placeholder="Jellyfin 路径前缀，如 /data/media" />
          <button class="btn btn-ghost btn-sm text-error" type="button" aria-label="移除路径映射" @click="removePathMapping(index)">
            <Icon name="trash" :size="15" />
          </button>
        </div>
        <p v-if="!form.pathMappings.length" class="rounded-lg border border-dashed border-white/10 px-3 py-4 text-center text-[11px] text-base-content/40">
          路径一致时无需配置；空行保存时会被忽略。
        </p>
      </div>
    </div>

    <div class="mt-4 flex flex-wrap items-center gap-2">
      <button class="btn btn-outline btn-sm" type="button" @click="test">
        <Icon name="link" :size="14" /> 测试连接
      </button>
      <span class="hint">配置保存后即启用刷新，无单独开关。</span>
    </div>
  </section>
</template>

<style scoped>
.field {
  display: flex;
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
