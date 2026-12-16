<script setup lang="ts">
import { computed, onBeforeUnmount, shallowRef, watch } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'
import { useRoute, useRouter } from 'vue-router'

import { apiRequest } from '@/api/client'
import {
  useChangesetQuery,
  useChangesetsQuery,
  useLibraryQuery,
} from '@/api/queries'
import type { ChangeOpDTO } from '@/api/types'
import EmptyState from '@/components/EmptyState.vue'
import Icon from '@/components/Icon.vue'
import OpCard from '@/components/OpCard.vue'
import PosterArt from '@/components/PosterArt.vue'
import ReviewBar from '@/components/ReviewBar.vue'
import ReviewList from '@/components/ReviewList.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import { useChangesetPlan } from '@/composables/useChangesetPlan'
import { groupOperations } from '@/lib/changeset'
import { itemTitle, kindLabel } from '@/lib/item'
import { useUiStore } from '@/stores/ui'

const route = useRoute()
const router = useRouter()
const ui = useUiStore()
const queryClient = useQueryClient()
const { planChangeset } = useChangesetPlan()

const libraryId = computed(() => String(route.params.libraryId ?? ''))
const routeChangesetId = computed(() =>
  typeof route.params.changesetId === 'string' ? route.params.changesetId : null,
)
const libraryQuery = useLibraryQuery(libraryId)
const library = computed(() => libraryQuery.data.value ?? null)
const changesetsQuery = useChangesetsQuery(libraryId)
const latestActive = computed(
  () =>
    changesetsQuery.data.value?.items.find((entry) =>
      ['planned', 'partially_applied', 'applying'].includes(entry.status),
    ) ?? null,
)
const resolvedId = computed(
  () => routeChangesetId.value ?? latestActive.value?.id ?? null,
)
const changesetQuery = useChangesetQuery(resolvedId)
const changeset = computed(() => changesetQuery.data.value ?? null)
const groups = computed(() =>
  changeset.value ? groupOperations(changeset.value) : [],
)

const activeKey = shallowRef<string | null>(null)
const selectedGroups = shallowRef<Set<string>>(new Set())
const opSelection = shallowRef<Record<string, Set<string>>>({})
const initializedFor = shallowRef<string | null>(null)

const activeGroup = computed(
  () =>
    groups.value.find((group) => group.key === activeKey.value) ??
    groups.value[0] ??
    null,
)

const headerTitle = computed(() => {
  const name = library.value?.name ?? '媒体库'
  if (changeset.value?.status === 'applied') return `已应用 · ${name}`
  if (changeset.value?.status === 'partially_applied') return `部分应用 · ${name}`
  if (changeset.value?.status === 'failed') return `应用失败 · ${name}`
  if (changeset.value?.status === 'undone') return `已撤销 · ${name}`
  return `待审核 · ${name}`
})

const statusHint = computed(() => {
  const status = changeset.value?.status
  if (status === 'applied') {
    return '当前批次已应用，只能撤销；重新生成变更单可继续整理。'
  }
  if (status === 'applying') return '正在应用，请稍候…'
  if (status === 'undone') return '当前批次已撤销，请重新生成变更单。'
  return '当前批次为 planned 状态，目标路径与勾选可编辑；应用后不可再改，只能撤销。'
})

watch(
  changeset,
  (value) => {
    if (!value || initializedFor.value === value.id) return
    initializedFor.value = value.id
    const nextGroups = groupOperations(value)
    const nextSelected = new Set<string>()
    const nextOps: Record<string, Set<string>> = {}
    for (const group of nextGroups) {
      const pending = group.operations.filter((op) => op.status === 'pending')
      const selectable = pending.length
        ? pending
        : group.operations.filter((op) => op.status === 'applied')
      nextOps[group.key] = new Set(selectable.map((op) => op.id))
      if (selectable.length) nextSelected.add(group.key)
    }
    selectedGroups.value = nextSelected
    opSelection.value = nextOps
    activeKey.value = nextGroups[0]?.key ?? null
  },
  { immediate: true },
)

watch(
  () => changeset.value?.status,
  (status) => {
    if (status === 'applied' || status === 'failed' || status === 'undone') {
      void queryClient.invalidateQueries({ queryKey: ['items'] })
      void queryClient.invalidateQueries({ queryKey: ['libraries'] })
      void queryClient.invalidateQueries({ queryKey: ['changesets'] })
    }
  },
)

let pollTimer: number | undefined
watch(
  () => changeset.value?.status,
  (status) => {
    if (pollTimer !== undefined) window.clearInterval(pollTimer)
    pollTimer = undefined
    if (status === 'applying') {
      pollTimer = window.setInterval(() => void changesetQuery.refetch(), 1000)
    }
  },
  { immediate: true },
)
onBeforeUnmount(() => {
  if (pollTimer !== undefined) window.clearInterval(pollTimer)
})

const selectedIds = computed(() => {
  const ids = new Set<string>()
  for (const group of groups.value) {
    if (!selectedGroups.value.has(group.key)) continue
    for (const id of opSelection.value[group.key] ?? []) ids.add(id)
  }
  return ids
})

const allOps = computed(() => groups.value.flatMap((group) => group.operations))
const selectedPendingIds = computed(() =>
  allOps.value
    .filter((op) => op.status === 'pending' && selectedIds.value.has(op.id))
    .map((op) => op.id),
)
const selectedAppliedIds = computed(() =>
  allOps.value
    .filter((op) => op.status === 'applied' && selectedIds.value.has(op.id))
    .map((op) => op.id),
)

function toggleGroup(key: string): void {
  const group = groups.value.find((entry) => entry.key === key)
  const nextSelected = new Set(selectedGroups.value)
  const nextOps = { ...opSelection.value }
  if (nextSelected.has(key)) {
    nextSelected.delete(key)
    nextOps[key] = new Set()
  } else {
    nextSelected.add(key)
    nextOps[key] = new Set(group?.operations.map((op) => op.id) ?? [])
  }
  selectedGroups.value = nextSelected
  opSelection.value = nextOps
}

function toggleOp(groupKey: string, op: ChangeOpDTO, selected: boolean): void {
  if (op.status !== 'pending' && op.status !== 'applied') return
  const next = new Set(opSelection.value[groupKey] ?? [])
  if (selected) next.add(op.id)
  else next.delete(op.id)
  opSelection.value = { ...opSelection.value, [groupKey]: next }
  if (selected) {
    selectedGroups.value = new Set([...selectedGroups.value, groupKey])
  }
}

function selectAll(): void {
  const nextGroups = new Set(groups.value.map((group) => group.key))
  const nextOps: Record<string, Set<string>> = {}
  for (const group of groups.value) {
    nextOps[group.key] = new Set(group.operations.map((op) => op.id))
  }
  selectedGroups.value = nextGroups
  opSelection.value = nextOps
}

function clearSelection(): void {
  selectedGroups.value = new Set()
  opSelection.value = {}
}

async function saveTarget(op: ChangeOpDTO, target: string): Promise<void> {
  const id = resolvedId.value
  if (!id) return
  try {
    await apiRequest(`/api/changesets/${id}/operations/${op.id}`, {
      method: 'PATCH',
      body: { target_path: target },
    })
    await changesetQuery.refetch()
    ui.pushToast('目标路径已更新', 'success')
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '更新目标路径失败', 'danger')
    await changesetQuery.refetch()
  }
}

async function applySelected(): Promise<void> {
  const ids = selectedPendingIds.value
  if (!ids.length) {
    ui.pushToast('没有勾选待应用操作。', 'warning')
    return
  }
  ui.openConfirm({
    title: `应用 ${ids.length} 个操作？`,
    text: '将重命名文件并写入 NFO / 海报 / STRM。目标文件存在同名时将追加 (1)。应用后可撤销。',
    confirmLabel: '应用',
    onConfirm: () => {
      void (async () => {
        try {
          await apiRequest(`/api/changesets/${resolvedId.value}/apply`, {
            method: 'POST',
            body: { op_ids: ids },
          })
          ui.pushToast('已开始应用操作', 'success')
          await changesetQuery.refetch()
        } catch (error) {
          ui.pushToast(error instanceof Error ? error.message : '应用失败', 'danger')
        }
      })()
    },
  })
}

async function undoSelected(): Promise<void> {
  const ids = selectedAppliedIds.value
  if (!ids.length) {
    ui.pushToast('没有勾选已应用操作。', 'warning')
    return
  }
  ui.openConfirm({
    title: `撤销 ${ids.length} 个操作？`,
    text: '将按反向操作恢复文件与元数据，并更新条目状态。',
    confirmLabel: '撤销',
    danger: true,
    onConfirm: () => {
      void (async () => {
        try {
          await apiRequest(`/api/changesets/${resolvedId.value}/undo`, {
            method: 'POST',
            body: { op_ids: ids },
          })
          ui.pushToast('已开始撤销操作', 'success')
          await changesetQuery.refetch()
        } catch (error) {
          ui.pushToast(error instanceof Error ? error.message : '撤销失败', 'danger')
        }
      })()
    },
  })
}

async function generateChangeset(): Promise<void> {
  const library = libraryId.value
  const changeset = await planChangeset(library)
  if (!changeset) return
  await queryClient.invalidateQueries({ queryKey: ['changesets'] })
  ui.pushToast('变更单已生成', 'success')
  await router.push({
    name: 'review',
    params: { libraryId: library, changesetId: changeset.id },
  })
}

function back(): void {
  void router.push({
    name: 'library',
    params: { libraryId: libraryId.value },
  })
}
</script>

<template>
  <div class="mx-auto max-w-[1600px] px-[max(16px,env(safe-area-inset-left,0px))] pb-16 pt-7">
    <button class="mb-2.5 inline-flex items-center gap-1.5 text-xs font-semibold text-base-content/60 hover:text-primary" type="button" @click="back">
      <Icon name="arrowLeft" :size="16" /> {{ library?.name ?? '媒体库' }}
    </button>

    <div class="mb-4 flex flex-wrap items-end justify-between gap-3">
      <div>
        <p class="eyebrow">变更单审核</p>
        <h1 class="text-3xl font-bold leading-tight">
          {{ changeset ? headerTitle : '待审核' }}
        </h1>
        <p class="mt-1 text-xs text-base-content/40">
          识别结果确认后生成 · 目标路径可编辑 · 无变化文件已剔除
        </p>
      </div>
      <div class="flex flex-wrap gap-2">
        <button class="btn btn-outline btn-sm" type="button" @click="selectAll">全选本页</button>
        <button class="btn btn-primary btn-sm" type="button" :disabled="!selectedPendingIds.length" @click="applySelected">
          应用选中操作
        </button>
      </div>
    </div>

    <EmptyState
      v-if="!resolvedId"
      title="没有待审核变更单"
      text="先在媒体库生成变更单，再回来审核目标路径并应用。"
    >
      <template #icon><Icon name="check" :size="24" /></template>
      <button class="btn btn-primary btn-sm" type="button" @click="generateChangeset">
        生成变更单
      </button>
    </EmptyState>

    <template v-else>
      <div
        v-if="changeset"
        class="mb-3.5 flex flex-wrap items-center gap-2 rounded-xl border border-primary/24 bg-primary/[0.07] px-3 py-2 text-xs text-[#a9c8ff]"
      >
        <Icon name="check" :size="16" />
        <span>
          变更单范围：{{ changeset.stats.items }} 部有变更 · {{ changeset.stats.ops }} 个操作 ·
          {{ changeset.stats.selected }} 个待应用；剔除 {{ changeset.stats.skipped_noop }} 个无变化操作。
        </span>
        <span class="ml-auto"><StatusBadge :status="changeset.status" /></span>
      </div>

      <div class="grid grid-cols-[minmax(320px,390px)_minmax(0,1fr)] items-start gap-3.5 max-md:grid-cols-1">
        <ReviewList
          :groups="groups"
          :active-key="activeKey"
          :selected-groups="selectedGroups"
          @activate="activeKey = $event"
          @toggle-group="toggleGroup"
        />

        <section v-if="activeGroup" class="min-w-0 rounded-[14px] border border-white/8 bg-base-200 p-4">
          <div class="mb-3 flex items-start gap-3 border-b border-white/8 pb-3">
            <div class="w-[64px] shrink-0">
              <PosterArt
                :item-id="activeGroup.top?.id ?? 'unknown'"
                :title="activeGroup.top ? itemTitle(activeGroup.top) : '未知条目'"
                :poster-url="activeGroup.top?.poster_url"
              />
            </div>
            <div class="min-w-0 flex-1">
              <div class="text-lg font-bold leading-tight">
                {{ activeGroup.top ? itemTitle(activeGroup.top) : '未知条目' }}
              </div>
              <div class="mt-1 break-all text-[11.5px] text-base-content/40">
                {{ activeGroup.top?.display_path ?? activeGroup.top?.source_path ?? '该项已不在条目表中' }}
              </div>
              <div v-if="activeGroup.top" class="text-[11.5px] text-base-content/40">
                解析：{{ activeGroup.top.title ?? '—' }} · {{ activeGroup.top.year ?? '—' }} ·
                {{ kindLabel(activeGroup.top) }} ｜ 匹配：{{ activeGroup.top.provider ?? '—' }}
                #{{ activeGroup.top.provider_id ?? '—' }} · {{ activeGroup.top.confidence ?? '—' }}
              </div>
            </div>
            <StatusBadge v-if="activeGroup.top" :status="activeGroup.top.status" />
          </div>

          <div class="flex flex-col gap-2">
            <OpCard
              v-for="op in activeGroup.operations"
              :key="op.id"
              :op="op"
              :selected="(opSelection[activeGroup.key] ?? new Set()).has(op.id)"
              @toggle="(op, selected) => toggleOp(activeGroup.key, op, selected)"
              @save="saveTarget"
            />
          </div>

          <div
            v-if="activeGroup.operations.some((op) => op.error)"
            class="mt-3 flex items-start gap-2 rounded-lg border border-warning/20 bg-warning/[0.08] px-2.5 py-2 text-[11.5px] text-warning"
          >
            <Icon name="alert" :size="14" />
            <span>
              预检提示：
              {{ activeGroup.operations.filter((op) => op.error).map((op) => op.error).join('；') }}
            </span>
          </div>

          <p class="mt-3 text-xs text-base-content/40">
            {{ statusHint }}
          </p>
        </section>

        <EmptyState
          v-else
          title="这个变更单没有操作"
          text="无变化文件已被剔除，或操作已全部处理。"
        >
          <template #icon><Icon name="check" :size="24" /></template>
        </EmptyState>
      </div>

      <ReviewBar
        :group-count="selectedGroups.size"
        :pending-count="selectedPendingIds.length"
        :applied-count="selectedAppliedIds.length"
        @clear="clearSelection"
        @apply="applySelected"
        @undo="undoSelected"
      />
    </template>
  </div>
</template>
