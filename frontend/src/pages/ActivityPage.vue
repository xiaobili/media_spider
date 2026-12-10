<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'
import { useRoute, useRouter } from 'vue-router'

import { apiRequest } from '@/api/client'
import { useLibrariesQuery, useRunQuery, useRunsQuery } from '@/api/queries'
import type { RunAcceptedDTO, RunDTO } from '@/api/types'
import EmptyState from '@/components/EmptyState.vue'
import Icon from '@/components/Icon.vue'
import LogView from '@/components/LogView.vue'
import RunStats from '@/components/RunStats.vue'
import StageStepper from '@/components/StageStepper.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import { useRunEvents } from '@/composables/useRunEvents'
import { formatDateTime } from '@/lib/format'
import { useUiStore } from '@/stores/ui'

const route = useRoute()
const router = useRouter()
const ui = useUiStore()
const queryClient = useQueryClient()

const activeRunId = shallowRef<string | null>(
  typeof route.query.run === 'string' ? route.query.run : null,
)
const runsQuery = useRunsQuery({})
const runs = computed(() => runsQuery.data.value?.items ?? [])
const librariesQuery = useLibrariesQuery()
const runQuery = useRunQuery(activeRunId)
const events = useRunEvents(computed(() => activeRunId.value))

const displayRun = computed<RunDTO | null>(
  () => events.state.value.snapshot ?? runQuery.data.value ?? null,
)
const status = computed(
  () => events.state.value.status !== 'idle' ? events.state.value.status : displayRun.value?.status ?? 'queued',
)
const libraryName = computed(
  () =>
    librariesQuery.data.value?.items.find(
      (library) => library.id === displayRun.value?.library_id,
    )?.name ?? '媒体库',
)
const modeLabel = computed(() => {
  if (displayRun.value?.kind === 'rescrape') return '重新刮削'
  return displayRun.value?.scan_mode === 'full' ? '全量识别' : '增量识别'
})
const percent = computed(() => {
  if (events.state.value.progress) return events.state.value.progress.percent
  if (status.value === 'completed') return 100
  const stage = displayRun.value?.stage
  if (stage === 'done') return 100
  if (stage === 'scrape') return 75
  if (stage === 'parse') return 50
  if (stage === 'scan') return 25
  return 0
})
const stats = computed(
  () => events.state.value.snapshot?.stats ?? displayRun.value?.stats ?? null,
)
const logs = computed(() => events.state.value.logs)
const running = computed(
  () => status.value === 'queued' || status.value === 'running',
)

watch(
  runs,
  (list) => {
    if (!activeRunId.value && list.length) {
      activeRunId.value = list[0].id
    }
  },
  { immediate: true },
)

watch(activeRunId, (id) => {
  void router.replace({
    name: 'activity',
    query: id ? { run: id } : {},
  })
})

watch(
  () => events.state.value.done,
  (done) => {
    if (!done) return
    void queryClient.invalidateQueries({ queryKey: ['runs'] })
    void queryClient.invalidateQueries({ queryKey: ['run'] })
    void queryClient.invalidateQueries({ queryKey: ['items'] })
    void queryClient.invalidateQueries({ queryKey: ['libraries'] })
  },
)

function selectRun(id: string): void {
  activeRunId.value = id
}

async function cancel(): Promise<void> {
  if (!activeRunId.value) return
  try {
    await apiRequest(`/api/runs/${activeRunId.value}/cancel`, { method: 'POST' })
    ui.pushToast('已请求取消识别', 'success')
    await queryClient.invalidateQueries({ queryKey: ['runs'] })
    await runQuery.refetch()
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '取消失败', 'danger')
  }
}

async function retry(): Promise<void> {
  if (!activeRunId.value) return
  try {
    const run = await apiRequest<RunAcceptedDTO>(
      `/api/runs/${activeRunId.value}/retry`,
      { method: 'POST' },
    )
    activeRunId.value = run.id
    ui.pushToast('已开始重试识别', 'success')
    await queryClient.invalidateQueries({ queryKey: ['runs'] })
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '重试失败', 'danger')
  }
}

async function plan(): Promise<void> {
  if (!displayRun.value) return
  try {
    const changeset = await apiRequest<{ id: string }>('/api/changesets', {
      method: 'POST',
      body: { library_id: displayRun.value.library_id },
    })
    ui.pushToast('变更单已生成', 'success')
    await router.push({
      name: 'review',
      params: {
        libraryId: displayRun.value.library_id,
        changesetId: changeset.id,
      },
    })
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '生成变更单失败', 'danger')
  }
}

function openLibrary(): void {
  if (!displayRun.value) return
  void router.push({
    name: 'library',
    params: { libraryId: displayRun.value.library_id },
  })
}
</script>

<template>
  <div class="mx-auto max-w-[1600px] px-[max(16px,env(safe-area-inset-left,0px))] pb-16 pt-7">
    <div class="mb-4 flex flex-wrap items-end justify-between gap-3">
      <div>
        <p class="eyebrow">活动</p>
        <h1 class="text-3xl font-bold leading-tight">运行与活动</h1>
        <p class="mt-1 text-xs text-base-content/40">
          支持增量 / 全量扫描；识别进度通过 SSE 推送，生成变更单与执行是独立步骤。
        </p>
      </div>
      <button v-if="displayRun" class="btn btn-outline btn-sm" type="button" @click="openLibrary">
        返回 {{ libraryName }}
      </button>
    </div>

    <EmptyState
      v-if="!runsQuery.isPending.value && !runs.length"
      title="还没有识别运行"
      text="在媒体库页点击「增量识别」或「全量识别」，运行进度会显示在这里。"
    >
      <template #icon><Icon name="activity" :size="24" /></template>
      <button class="btn btn-primary btn-sm" type="button" @click="router.push({ name: 'home' })">
        去媒体库
      </button>
    </EmptyState>

    <div v-else class="grid grid-cols-[minmax(0,1.65fr)_minmax(260px,0.85fr)] items-start gap-3.5 max-md:grid-cols-1">
      <section class="rounded-xl border border-white/8 bg-base-200 p-4">
        <template v-if="displayRun">
          <div class="mb-3 flex items-start justify-between gap-3">
            <div>
              <h2 class="text-[15px] font-semibold">
                {{ libraryName }} · {{ modeLabel }}
              </h2>
              <p class="text-xs text-base-content/40">
                {{ status === 'running' ? `正在${modeLabel}` : `运行${status}` }}
                · {{ formatDateTime(displayRun.started_at ?? displayRun.created_at) }}
              </p>
            </div>
            <StatusBadge :status="status" />
          </div>

          <StageStepper :stage="displayRun.stage" :status="status" />

          <div class="mb-3.5 mt-3 flex items-center gap-2.5">
            <progress class="progress progress-primary h-1.5 flex-1" :value="percent" max="100"></progress>
            <span class="mono text-[11px] text-base-content/40">{{ percent }}%</span>
          </div>

          <RunStats v-if="stats" :stats="stats" />

          <div class="mt-3.5 flex flex-wrap gap-2">
            <button v-if="running" class="btn btn-error btn-outline btn-sm" type="button" @click="cancel">
              取消识别
            </button>
            <button
              v-if="!running && (status === 'failed' || status === 'cancelled' || status === 'interrupted')"
              class="btn btn-primary btn-sm"
              type="button"
              @click="retry"
            >
              重试识别
            </button>
            <button class="btn btn-outline btn-sm" type="button" @click="openLibrary">
              查看识别结果
            </button>
            <button
              v-if="!running && status === 'completed'"
              class="btn btn-primary btn-sm"
              type="button"
              @click="plan"
            >
              生成变更单
            </button>
          </div>
        </template>
        <div v-else class="flex items-center justify-center gap-2 py-16 text-sm text-base-content/50">
          <span class="loading loading-spinner loading-sm"></span> 加载运行…
        </div>
      </section>

      <aside class="rounded-xl border border-white/8 bg-base-200 p-4">
        <div class="mb-3 flex items-center justify-between gap-3">
          <h2 class="text-[15px] font-semibold">最近运行</h2>
          <span class="text-[11px] text-base-content/40">最近 20 条</span>
        </div>
        <div class="flex flex-col gap-2">
          <button
            v-for="run in runs"
            :key="run.id"
            class="flex items-center gap-2.5 rounded-[10px] border border-white/8 bg-base-200 px-2.5 py-2.5 text-left hover:border-white/15 hover:bg-base-300"
            :class="{ 'border-primary/30 bg-primary/[0.06]': run.id === activeRunId }"
            type="button"
            @click="selectRun(run.id)"
          >
            <span
              class="h-2 w-2 shrink-0 rounded-full"
              :class="{
                'bg-success': run.status === 'completed',
                'bg-error': run.status === 'failed',
                'bg-primary': run.status === 'running' || run.status === 'queued',
                'bg-warning': run.status === 'interrupted',
                'bg-base-content/30': run.status === 'cancelled',
              }"
            ></span>
            <span class="min-w-0 flex-1">
              <span class="block truncate text-xs font-semibold">
                {{ formatDateTime(run.started_at ?? run.created_at) }} ·
                {{ run.kind === 'rescrape' ? '重新刮削' : run.scan_mode === 'full' ? '全量' : '增量' }}
              </span>
              <span class="block truncate text-[10.5px] text-base-content/40">
                处理 {{ run.stats.processed }} · 跳过 {{ run.stats.skipped }} · {{ run.stats.missing }} 缺失
              </span>
            </span>
            <StatusBadge :status="run.status" />
          </button>
          <p v-if="!runs.length" class="py-8 text-center text-xs text-base-content/40">
            还没有运行记录。
          </p>
        </div>
      </aside>
    </div>

    <section v-if="displayRun" class="mt-3.5 rounded-xl border border-white/8 bg-base-200 p-4">
      <div class="mb-3 flex items-center justify-between gap-3">
        <h2 class="text-[15px] font-semibold">实时日志</h2>
        <span class="text-[11px] text-base-content/40">SSE · 自动滚动</span>
      </div>
      <LogView :logs="logs" />
    </section>
  </div>
</template>
