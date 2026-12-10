<script setup lang="ts">
import { computed, shallowRef } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'

import { apiRequest } from '@/api/client'
import { useEndpointsQuery } from '@/api/queries'
import type { EndpointDTO } from '@/api/types'
import EndpointModal from '@/components/EndpointModal.vue'
import Icon from '@/components/Icon.vue'
import { useUiStore } from '@/stores/ui'

const ui = useUiStore()
const queryClient = useQueryClient()
const endpointsQuery = useEndpointsQuery()
const endpoints = computed(() => endpointsQuery.data.value?.items ?? [])
const modalOpen = shallowRef(false)

const CAPABILITY_LABELS: Record<string, string> = {
  list: 'list',
  stat: 'stat',
  mkdir: 'mkdir',
  rename: 'rename',
  move: 'move',
  upload: 'upload',
  write_text: 'write',
  delete: 'delete',
  hash: 'hash',
  playback_url: 'playback',
}

function capabilities(endpoint: EndpointDTO): string[] {
  if (!endpoint.capabilities) return []
  return Object.entries(CAPABILITY_LABELS)
    .filter(([key]) => Boolean(endpoint.capabilities?.[key as keyof typeof endpoint.capabilities]))
    .map(([, label]) => label)
}

function status(endpoint: EndpointDTO): string {
  return endpoint.capabilities_checked_at ? '已检查' : '未测试'
}

async function testEndpoint(endpoint: EndpointDTO): Promise<void> {
  try {
    const result = await apiRequest<{ ok: boolean; message?: string | null }>(
      `/api/endpoints/${endpoint.id}/test`,
      { method: 'POST' },
    )
    ui.pushToast(
      result.ok ? (result.message ?? '连接成功') : (result.message ?? '连接失败'),
      result.ok ? 'success' : 'danger',
    )
    await queryClient.invalidateQueries({ queryKey: ['endpoints'] })
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '测试连接失败', 'danger')
  }
}

function deleteEndpoint(endpoint: EndpointDTO): void {
  ui.openConfirm({
    title: `删除端点「${endpoint.name}」？`,
    text: '被媒体库引用的端点无法删除；删除后不可恢复。',
    confirmLabel: '删除',
    danger: true,
    onConfirm: () => {
      void (async () => {
        try {
          await apiRequest(`/api/endpoints/${endpoint.id}`, { method: 'DELETE' })
          await queryClient.invalidateQueries({ queryKey: ['endpoints'] })
          ui.pushToast('已删除端点', 'success')
        } catch (error) {
          ui.pushToast(error instanceof Error ? error.message : '删除失败', 'danger')
        }
      })()
    },
  })
}
</script>

<template>
  <section class="rounded-xl border border-white/8 bg-base-200 p-5">
    <div class="mb-4 flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 class="text-lg font-semibold">端点</h2>
        <p class="text-xs text-base-content/40">OpenList 或本地文件系统。所有写操作经过变更单。</p>
      </div>
      <button class="btn btn-outline btn-sm" type="button" @click="modalOpen = true">
        <Icon name="plus" :size="14" /> 添加端点
      </button>
    </div>

    <div class="overflow-x-auto rounded-xl border border-white/8">
      <table class="table table-sm min-w-[720px]">
        <thead><tr><th>名称</th><th>类型</th><th>地址</th><th>能力</th><th>状态</th><th></th></tr></thead>
        <tbody>
          <tr v-for="endpoint in endpoints" :key="endpoint.id">
            <td class="font-semibold">{{ endpoint.name }}</td>
            <td><span class="chip">{{ endpoint.kind }}</span></td>
            <td class="mono max-w-[260px] truncate text-[10.5px]">
              {{ endpoint.base_url ?? endpoint.root_path }}
            </td>
            <td>
              <div class="flex flex-wrap gap-1">
                <span
                  v-for="capability in capabilities(endpoint)"
                  :key="capability"
                  class="rounded border border-white/8 px-1.5 py-0.5 font-mono text-[9.5px] text-base-content/40"
                >
                  {{ capability }}
                </span>
                <span v-if="!capabilities(endpoint).length" class="text-[11px] text-base-content/30">—</span>
              </div>
            </td>
            <td>
              <span class="badge badge-sm tone-green border">
                <Icon name="check" :size="10" /> {{ status(endpoint) }}
              </span>
            </td>
            <td class="whitespace-nowrap">
              <button class="btn btn-ghost btn-sm" type="button" @click="testEndpoint(endpoint)">测试</button>
              <button class="btn btn-ghost btn-sm text-error" type="button" @click="deleteEndpoint(endpoint)">删除</button>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-if="!endpoints.length" class="px-4 py-10 text-center text-xs text-base-content/40">
        还没有端点。添加一个 OpenList 或本地路径端点开始。
      </p>
    </div>
    <p class="mt-3 text-[10.5px] text-base-content/40">
      OpenList 的 QUARK 驱动存在最终一致性延迟；测试连接成功不代表同名覆盖可用。
    </p>

    <EndpointModal
      :open="modalOpen"
      @close="modalOpen = false"
      @created="modalOpen = false"
    />
  </section>
</template>

<style scoped>
.chip {
  display: inline-flex;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.08);
  background: #171c24;
  padding: 2px 7px;
  font-size: 10.5px;
  font-weight: 600;
  color: rgba(242, 245, 249, 0.6);
}
</style>
