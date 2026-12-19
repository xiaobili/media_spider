<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'
import { useRoute, useRouter } from 'vue-router'

import { apiRequest } from '@/api/client'
import {
  useChangesetsQuery,
  useEndpointsQuery,
  useLibraryItemsQuery,
  useLibraryQuery,
} from '@/api/queries'
import type {
  CacheDeleteDTO,
  ItemSummaryDTO,
  RunAcceptedDTO,
  RunDTO,
} from '@/api/types'
import ChangesetDrawer from '@/components/ChangesetDrawer.vue'
import EmptyState from '@/components/EmptyState.vue'
import Icon from '@/components/Icon.vue'
import ItemTable from '@/components/ItemTable.vue'
import LibraryHeader from '@/components/LibraryHeader.vue'
import LibraryHistory from '@/components/LibraryHistory.vue'
import LibraryToolbar from '@/components/LibraryToolbar.vue'
import PosterGrid from '@/components/PosterGrid.vue'
import SelectionBar from '@/components/SelectionBar.vue'
import { useChangesetPlan } from '@/composables/useChangesetPlan'
import { useDebounce } from '@/composables/useDebounce'
import { invalidateAfterCacheClear } from '@/lib/cacheInvalidation'
import { itemTitle } from '@/lib/item'
import {
  filterItems,
  type LibraryFilter,
  type LibrarySort,
} from '@/lib/library'
import { useUiStore } from '@/stores/ui'

const route = useRoute()
const router = useRouter()
const ui = useUiStore()
const queryClient = useQueryClient()
const { planChangeset } = useChangesetPlan()

const libraryId = computed(() => String(route.params.libraryId ?? ''))
const libraryQuery = useLibraryQuery(libraryId)
const endpointsQuery = useEndpointsQuery()
const library = computed(() => libraryQuery.data.value ?? null)
const endpointName = computed(
  () =>
    endpointsQuery.data.value?.items.find(
      (endpoint) => endpoint.id === library.value?.endpoint_id,
    )?.name ?? '端点',
)

const tab = computed(() =>
  route.query.tab === 'history' ? 'history' : 'browse',
)
const filter = shallowRef<LibraryFilter>('all')
const q = shallowRef('')
const debouncedQ = useDebounce(q, 250)
const sort = shallowRef<LibrarySort>('recent')
const view = shallowRef<'grid' | 'list'>('grid')
const selectionMode = shallowRef(false)
const selected = shallowRef<Set<string>>(new Set())
const activeChangesetId = shallowRef<string | null>(null)

const filters = computed(() => ({
  filter: filter.value,
  q: debouncedQ.value,
  sort: sort.value,
}))
const itemsQuery = useLibraryItemsQuery(libraryId, filters)
const items = computed(
  () => itemsQuery.data.value?.pages.flatMap((page) => page.items) ?? [],
)
const displayItems = computed(() =>
  filterItems(items.value, {
    filter: filter.value,
    // The server query already matched title/original/aliases; re-filtering
    // here would drop alias-only matches because summaries do not expose aliases.
    q: '',
    sort: sort.value,
  }),
)
const changesetsQuery = useChangesetsQuery(libraryId)
const changesets = computed(() => changesetsQuery.data.value?.items ?? [])

const TERMINAL_RUN = new Set(['completed', 'failed', 'cancelled', 'interrupted'])

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms))
}

async function invalidateAll(): Promise<void> {
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: ['items'] }),
    queryClient.invalidateQueries({ queryKey: ['libraries'] }),
    queryClient.invalidateQueries({ queryKey: ['changesets'] }),
  ])
}

function setTab(value: 'browse' | 'history'): void {
  void router.push({
    name: 'library',
    params: { libraryId: libraryId.value },
    query: value === 'browse' ? {} : { tab: value },
  })
}

function openReview(): void {
  void router.push({
    name: 'review',
    params: { libraryId: libraryId.value },
  })
}

function openItem(item: ItemSummaryDTO): void {
  void router.push({ name: 'item', params: { itemId: item.id } })
}

function toggleSelect(item: ItemSummaryDTO): void {
  const next = new Set(selected.value)
  if (next.has(item.id)) next.delete(item.id)
  else next.add(item.id)
  selected.value = next
}

function clearSelection(): void {
  selected.value = new Set()
  selectionMode.value = false
}

function toggleSelectionMode(): void {
  selectionMode.value = !selectionMode.value
  if (!selectionMode.value) selected.value = new Set()
}

async function startRun(mode: 'incremental' | 'full'): Promise<void> {
  try {
    const run = await apiRequest<RunAcceptedDTO>(
      `/api/libraries/${libraryId.value}/runs`,
      { method: 'POST', body: { scan_mode: mode } },
    )
    ui.pushToast(`${mode === 'full' ? '全量' : '增量'}识别已开始`, 'info')
    await router.push({ name: 'activity', query: { run: run.id } })
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '启动识别失败', 'danger')
  }
}

async function testLibrary(): Promise<void> {
  try {
    const result = await apiRequest<{ ok: boolean; message?: string | null }>(
      `/api/libraries/${libraryId.value}/test`,
      { method: 'POST' },
    )
    ui.pushToast(
      result.ok ? (result.message ?? '端点连接正常') : (result.message ?? '端点连接失败'),
      result.ok ? 'success' : 'danger',
    )
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '测试连接失败', 'danger')
  }
}

function editLibrary(): void {
  if (library.value) ui.openLibraryWizard(library.value)
}

function deleteLibrary(): void {
  ui.openConfirm({
    title: '删除媒体库？',
    text: '仅删除媒体库配置与历史记录，不会删除媒体文件或已整理内容。',
    confirmLabel: '删除',
    danger: true,
    onConfirm: () => {
      void (async () => {
        try {
          await apiRequest(`/api/libraries/${libraryId.value}`, { method: 'DELETE' })
          await queryClient.invalidateQueries({ queryKey: ['libraries'] })
          ui.pushToast('已删除媒体库配置', 'success')
          await router.push({ name: 'home' })
        } catch (error) {
          ui.pushToast(error instanceof Error ? error.message : '删除失败', 'danger')
        }
      })()
    },
  })
}

function clearLibraryCache(): void {
  if (!library.value) return
  ui.openConfirm({
    title: '删除数据库缓存？',
    text: '将删除该媒体库在本地数据库中的条目、文件、匹配候选及人工匹配记录，不会删除端点或磁盘上的媒体文件；下次识别将重新扫描。',
    confirmLabel: '删除缓存',
    danger: true,
    onConfirm: () => {
      void (async () => {
        try {
          const result = await apiRequest<CacheDeleteDTO>(
            `/api/libraries/${libraryId.value}/cache`,
            { method: 'DELETE' },
          )
          await invalidateAfterCacheClear(queryClient, {
            libraryId: libraryId.value,
          })
          clearSelection()
          ui.pushToast(`已删除 ${result.deleted_items} 个条目的数据库缓存`, 'success')
        } catch (error) {
          ui.pushToast(error instanceof Error ? error.message : '删除数据库缓存失败', 'danger')
        }
      })()
    },
  })
}

function clearItemCache(item: ItemSummaryDTO): void {
  ui.openConfirm({
    title: `删除「${itemTitle(item)}」的数据库缓存？`,
    text: '将删除该条目及其单集在本地数据库中的记录、匹配候选及人工匹配记录，不会删除端点或磁盘上的媒体文件；下次识别将重新扫描。',
    confirmLabel: '删除缓存',
    danger: true,
    onConfirm: () => {
      void (async () => {
        try {
          const result = await apiRequest<CacheDeleteDTO>(
            `/api/items/${item.id}/cache`,
            { method: 'DELETE' },
          )
          await invalidateAfterCacheClear(queryClient, {
            libraryId: item.library_id,
            deletedItemId: item.id,
          })
          ui.pushToast(`已删除 ${result.deleted_items} 个条目的数据库缓存`, 'success')
        } catch (error) {
          ui.pushToast(error instanceof Error ? error.message : '删除数据库缓存失败', 'danger')
        }
      })()
    },
  })
}

async function planItems(itemIds: string[]): Promise<void> {
  if (!itemIds.length) return
  const changeset = await planChangeset(libraryId.value, itemIds)
  if (!changeset) return
  await queryClient.invalidateQueries({ queryKey: ['changesets'] })
  ui.pushToast('变更单已生成', 'success')
  await router.push({
    name: 'review',
    params: { libraryId: libraryId.value, changesetId: changeset.id },
  })
}

async function scanItem(item: ItemSummaryDTO): Promise<void> {
  try {
    const run = await apiRequest<RunAcceptedDTO>(`/api/items/${item.id}/scan`, {
      method: 'POST',
    })
    ui.pushToast('已开始扫描本条目', 'info')
    await router.push({ name: 'activity', query: { run: run.id } })
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '扫描失败', 'danger')
  }
}

async function rescrapeItem(item: ItemSummaryDTO): Promise<void> {
  try {
    const run = await apiRequest<RunAcceptedDTO>(
      `/api/items/${item.id}/rescrape`,
      { method: 'POST' },
    )
    ui.pushToast('已开始重新刮削', 'info')
    await router.push({ name: 'activity', query: { run: run.id } })
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '重新刮削失败', 'danger')
  }
}

async function ignoreItem(item: ItemSummaryDTO): Promise<void> {
  try {
    await apiRequest(`/api/items/${item.id}/ignore`, { method: 'POST' })
    await invalidateAll()
    ui.pushToast('已忽略条目', 'success')
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '忽略失败', 'danger')
  }
}

function handleAction(payload: { type: string; item: ItemSummaryDTO }): void {
  const { type, item } = payload
  if (type === 'open') openItem(item)
  else if (type === 'scan') void scanItem(item)
  else if (type === 'rescrape') void rescrapeItem(item)
  else if (type === 'plan') void planItems([item.id])
  else if (type === 'clearCache') clearItemCache(item)
  else if (type === 'ignore') void ignoreItem(item)
  else if (type === 'rename') {
    void router.push({ name: 'item', params: { itemId: item.id } })
  }
}

async function planSelected(): Promise<void> {
  if (!selected.value.size) {
    ui.pushToast('请先选择要生成变更单的条目。', 'warning')
    return
  }
  await planItems([...selected.value])
}

async function scanSelected(): Promise<void> {
  const ids = [...selected.value]
  if (!ids.length) {
    ui.pushToast('请先选择要识别的条目。', 'warning')
    return
  }
  ui.openProgress('正在识别所选条目', [
    `读取 ${ids.length} 部电影 / 剧集…`,
    '逐条扫描并对账…',
    '更新候选与置信度…',
  ])
  try {
    for (let index = 0; index < ids.length; index += 1) {
      ui.setProgress(
        Math.round((index / ids.length) * 100),
        `识别 ${index + 1}/${ids.length}`,
      )
      const run = await apiRequest<RunAcceptedDTO>(
        `/api/items/${ids[index]}/scan`,
        { method: 'POST' },
      )
      for (;;) {
        const detail = await apiRequest<RunDTO>(`/api/runs/${run.id}`)
        if (TERMINAL_RUN.has(detail.status)) break
        await sleep(1000)
      }
    }
    ui.setProgress(100, '完成')
    ui.closeModal()
    ui.pushToast(`已识别 ${ids.length} 部`, 'success')
    clearSelection()
    await invalidateAll()
  } catch (error) {
    ui.closeModal()
    ui.pushToast(error instanceof Error ? error.message : '批量识别失败', 'danger')
  }
}

async function ignoreSelected(): Promise<void> {
  const ids = [...selected.value]
  if (!ids.length) {
    ui.pushToast('请先选择要忽略的条目。', 'warning')
    return
  }
  try {
    for (const id of ids) {
      await apiRequest(`/api/items/${id}/ignore`, { method: 'POST' })
    }
    ui.pushToast(`已忽略 ${ids.length} 部`, 'success')
    clearSelection()
    await invalidateAll()
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '批量忽略失败', 'danger')
  }
}

async function loadMore(): Promise<void> {
  await itemsQuery.fetchNextPage()
}

watch(libraryId, () => {
  filter.value = 'all'
  q.value = ''
  sort.value = 'recent'
  view.value = 'grid'
  clearSelection()
  activeChangesetId.value = null
})
</script>

<template>
  <div
    class="mx-auto max-w-[1600px] px-[max(16px,env(safe-area-inset-left,0px))] pb-16 pt-7"
  >
    <div v-if="libraryQuery.isPending.value" class="flex items-center gap-2 py-16 text-sm text-base-content/50">
      <span class="loading loading-spinner loading-sm"></span> 加载媒体库…
    </div>

    <EmptyState
      v-else-if="!library"
      title="媒体库不存在"
      text="这个媒体库可能已被删除，或链接不正确。"
    >
      <template #icon><Icon name="film" :size="24" /></template>
      <button class="btn btn-primary btn-sm" type="button" @click="router.push({ name: 'home' })">
        返回首页
      </button>
    </EmptyState>

    <template v-else>
      <LibraryHeader
        :library="library"
        :endpoint-name="endpointName"
        @start-run="startRun"
        @test="testLibrary"
        @edit="editLibrary"
        @delete="deleteLibrary"
        @clear-cache="clearLibraryCache"
        @open-review="openReview"
      />

      <div class="tabs tabs-border mb-4" role="tablist">
        <button
          class="tab"
          :class="tab === 'browse' ? 'tab-active' : ''"
          type="button"
          role="tab"
          @click="setTab('browse')"
        >
          浏览
        </button>
        <button class="tab" type="button" role="tab" @click="openReview">
          待审核
          <span v-if="library.stats.review_count" class="ml-1 rounded-full bg-base-300 px-1.5 text-[10.5px]">
            {{ library.stats.review_count }}
          </span>
        </button>
        <button
          class="tab"
          :class="tab === 'history' ? 'tab-active' : ''"
          type="button"
          role="tab"
          @click="setTab('history')"
        >
          整理记录
        </button>
      </div>

      <template v-if="tab === 'history'">
        <LibraryHistory :changesets="changesets" @open="activeChangesetId = $event" />
      </template>

      <template v-else>
        <LibraryToolbar
          :filter="filter"
          :q="q"
          :sort="sort"
          :view="view"
          :selection-mode="selectionMode"
          @update:filter="filter = $event"
          @update:q="q = $event"
          @update:sort="sort = $event"
          @update:view="view = $event"
          @toggle-selection="toggleSelectionMode"
        />

        <div v-if="itemsQuery.isPending.value" class="flex items-center gap-2 py-16 text-sm text-base-content/50">
          <span class="loading loading-spinner loading-sm"></span> 加载条目…
        </div>

        <EmptyState
          v-else-if="itemsQuery.isError.value"
          title="加载条目失败"
          text="无法从后端读取条目。检查服务状态后重试。"
        >
          <template #icon><Icon name="alert" :size="24" /></template>
          <button class="btn btn-outline btn-sm" type="button" @click="itemsQuery.refetch()">
            重试
          </button>
        </EmptyState>

        <EmptyState
          v-else-if="!displayItems.length"
          :title="library.stats.item_count ? '没有匹配的条目' : '还没有条目'"
          :text="
            library.stats.item_count
              ? '换一个关键词或清除筛选，看看这个库里的其他内容。'
              : '点击增量识别，扫描这个媒体库里的影视文件。'
          "
        >
          <template #icon><Icon :name="library.stats.item_count ? 'search' : 'film'" :size="24" /></template>
          <button
            v-if="library.stats.item_count"
            class="btn btn-outline btn-sm"
            type="button"
            @click="filter = 'all'; q = ''; sort = 'recent'"
          >
            清除筛选
          </button>
          <button
            v-else
            class="btn btn-primary btn-sm"
            type="button"
            @click="startRun('incremental')"
          >
            <Icon name="play" :size="14" /> 增量识别
          </button>
        </EmptyState>

        <template v-else>
          <PosterGrid
            v-if="view === 'grid'"
            :items="displayItems"
            :library="library"
            :selection-mode="selectionMode"
            :selected="selected"
            @open="openItem"
            @select="toggleSelect"
            @action="handleAction"
          />
          <ItemTable
            v-else
            :items="displayItems"
            :library="library"
            :selection-mode="selectionMode"
            :selected="selected"
            @open="openItem"
            @select="toggleSelect"
          />

          <div v-if="itemsQuery.hasNextPage.value" class="mt-5 flex justify-center">
            <button
              class="btn btn-outline btn-sm"
              type="button"
              :disabled="itemsQuery.isFetchingNextPage.value"
              @click="loadMore"
            >
              <span
                v-if="itemsQuery.isFetchingNextPage.value"
                class="loading loading-spinner loading-xs"
              ></span>
              加载更多
            </button>
          </div>
        </template>

        <SelectionBar
          v-if="selectionMode && selected.size"
          :count="selected.size"
          @clear="clearSelection"
          @plan="planSelected"
          @scan="scanSelected"
          @ignore="ignoreSelected"
        />
      </template>
    </template>

    <ChangesetDrawer
      :changeset-id="activeChangesetId"
      @close="activeChangesetId = null"
    />
  </div>
</template>
