<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'

import { apiRequest } from '@/api/client'
import { useChangesetQuery } from '@/api/queries'
import type { ChangeOpDTO } from '@/api/types'
import Icon from '@/components/Icon.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import { useUiStore } from '@/stores/ui'

const props = defineProps<{ changesetId: string | null }>()
const emit = defineEmits<{ close: [] }>()

const ui = useUiStore()
const queryClient = useQueryClient()
const pending = ref(false)
const changesetQuery = useChangesetQuery(() => props.changesetId)
const changeset = computed(() => changesetQuery.data.value ?? null)
let pollTimer: number | undefined

const OP_LABELS: Record<string, string> = {
  mkdir: '建目录',
  rename: '重命名',
  move: '移动',
  upload: '上传',
  write_text: '写入',
}
const ROLE_LABELS: Record<string, string> = {
  video: '视频',
  subtitle: '字幕',
  nfo: 'NFO',
  poster: '海报',
  fanart: '背景',
  strm: 'STRM',
  movie_nfo: '电影 NFO',
  episode_nfo: '单集 NFO',
  tvshow_nfo: '剧集 NFO',
}

function opLabel(op: ChangeOpDTO): string {
  const role = op.role ? ROLE_LABELS[op.role] : ''
  const kind = OP_LABELS[op.kind] ?? op.kind
  return role ? `${role} · ${kind}` : kind
}

function stopPolling(): void {
  if (pollTimer !== undefined) window.clearInterval(pollTimer)
  pollTimer = undefined
}

watch(
  () => changeset.value?.status,
  (status) => {
    stopPolling()
    if (status === 'applying') {
      pollTimer = window.setInterval(() => void changesetQuery.refetch(), 1000)
    }
  },
  { immediate: true },
)

onBeforeUnmount(stopPolling)

async function invalidate(): Promise<void> {
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: ['changeset'] }),
    queryClient.invalidateQueries({ queryKey: ['changesets'] }),
    queryClient.invalidateQueries({ queryKey: ['items'] }),
    queryClient.invalidateQueries({ queryKey: ['libraries'] }),
  ])
}

async function act(action: 'apply' | 'undo' | 'retry'): Promise<void> {
  const id = props.changesetId
  if (!id || pending.value) return
  pending.value = true
  try {
    await apiRequest(`/api/changesets/${id}/${action}`, { method: 'POST' })
    ui.pushToast(
      action === 'apply' ? '已开始应用变更单' : action === 'undo' ? '已开始撤销变更单' : '已开始重试变更单',
      'success',
    )
    await invalidate()
    await changesetQuery.refetch()
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '操作失败', 'danger')
  } finally {
    pending.value = false
  }
}

function close(): void {
  stopPolling()
  emit('close')
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') close()
}
</script>

<template>
  <Teleport to="body">
    <div
      v-if="changesetId"
      class="fixed inset-0 z-[70] flex justify-end bg-[rgba(4,6,9,0.66)] backdrop-blur-[5px]"
      @click.self="close"
      @keydown="onKeydown"
    >
      <aside
        class="h-full w-[min(640px,100%)] overflow-auto border-l border-white/15 bg-base-200 shadow-2xl"
        role="dialog"
        aria-modal="true"
        aria-labelledby="drawer-title"
      >
        <header
          class="sticky top-0 z-10 flex items-center justify-between gap-3 border-b border-white/8 bg-[rgba(17,21,27,0.95)] px-4.5 py-4 backdrop-blur-[12px]"
        >
          <div>
            <h2 id="drawer-title" class="text-[17px] font-semibold">
              整理记录 · {{ changeset?.created_at ? new Date(changeset.created_at).toLocaleString('zh-CN') : '' }}
            </h2>
            <p class="text-xs text-base-content/40">{{ changesetId }}</p>
          </div>
          <div class="flex items-center gap-1.5">
            <StatusBadge v-if="changeset" :status="changeset.status === 'applied' ? 'applied_cs' : changeset.status" />
            <button class="btn btn-ghost btn-sm btn-square" type="button" aria-label="关闭" @click="close">
              <Icon name="close" :size="18" />
            </button>
          </div>
        </header>

        <div v-if="!changeset" class="flex items-center justify-center gap-2 py-16 text-sm text-base-content/50">
          <span class="loading loading-spinner loading-sm"></span> 加载变更单…
        </div>

        <div v-else class="p-4.5">
          <div class="mb-4 grid grid-cols-[repeat(auto-fit,minmax(105px,1fr))] gap-2">
            <div class="stat-card">
              <div class="text-[17px] font-bold">{{ changeset.stats.selected }}</div>
              <div class="text-[10px] text-base-content/40">待应用</div>
            </div>
            <div class="stat-card">
              <div class="text-[17px] font-bold">{{ changeset.stats.items }}</div>
              <div class="text-[10px] text-base-content/40">有变更</div>
            </div>
            <div class="stat-card">
              <div class="text-[17px] font-bold">{{ changeset.stats.ops }}</div>
              <div class="text-[10px] text-base-content/40">操作</div>
            </div>
            <div class="stat-card">
              <div class="text-[17px] font-bold">{{ changeset.stats.skipped_noop }}</div>
              <div class="text-[10px] text-base-content/40">无变化剔除</div>
            </div>
            <div class="stat-card">
              <div class="text-[17px] font-bold">{{ changeset.stats.review }}</div>
              <div class="text-[10px] text-base-content/40">待审</div>
            </div>
          </div>

          <div class="flex flex-col gap-2">
            <div
              v-for="op in changeset.operations"
              :key="op.id"
              class="rounded-[10px] border border-white/8 bg-white/[0.012] p-2.5"
            >
              <div class="mb-1 flex flex-wrap items-center gap-1.5">
                <span class="text-[10px] font-bold uppercase tracking-[0.06em] text-primary">
                  {{ opLabel(op) }}
                </span>
                <span class="mono text-[11.5px] text-base-content/50">{{ op.confidence ?? '—' }}</span>
                <StatusBadge :status="op.status === 'applied' ? 'applied_cs' : op.status" />
              </div>
              <div class="mono flex flex-wrap items-center gap-1.5 text-[10.5px] text-base-content/60">
                <span>{{ op.source_path ?? '—' }}</span>
                <span>→</span>
                <span>{{ op.target_path ?? '—' }}</span>
              </div>
              <p v-if="op.error" class="mt-1 text-[11px] text-error">{{ op.error }}</p>
            </div>
          </div>

          <div class="mt-3.5 flex flex-wrap gap-2">
            <button
              v-if="changeset.status === 'planned' || changeset.status === 'partially_applied'"
              class="btn btn-primary btn-sm"
              type="button"
              :disabled="pending"
              @click="act('apply')"
            >
              应用剩余
            </button>
            <button
              v-if="changeset.status === 'failed'"
              class="btn btn-primary btn-sm"
              type="button"
              :disabled="pending"
              @click="act('retry')"
            >
              重试
            </button>
            <button
              v-if="changeset.status === 'applied' || changeset.status === 'partially_applied'"
              class="btn btn-error btn-outline btn-sm"
              type="button"
              :disabled="pending"
              @click="act('undo')"
            >
              撤销变更单
            </button>
          </div>
          <p class="mt-3.5 text-xs text-base-content/40">
            操作按条目分组；应用 / 撤销通过轮询更新状态。
          </p>
        </div>
      </aside>
    </div>
  </Teleport>
</template>

<style scoped>
.stat-card {
  border-radius: 9px;
  border: 1px solid rgba(255, 255, 255, 0.08);
  background: rgba(255, 255, 255, 0.025);
  padding: 9px 10px;
}
</style>
