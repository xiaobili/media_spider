<script setup lang="ts">
import { computed } from 'vue'
import { useQueries, useQueryClient } from '@tanstack/vue-query'
import { useRouter } from 'vue-router'

import { apiRequest } from '@/api/client'
import { useLibrariesQuery } from '@/api/queries'
import type {
  CacheDeleteDTO,
  ItemSummaryDTO,
  PageOf,
  RunAcceptedDTO,
} from '@/api/types'
import EmptyState from '@/components/EmptyState.vue'
import Icon from '@/components/Icon.vue'
import LibraryCard from '@/components/LibraryCard.vue'
import PosterRow from '@/components/PosterRow.vue'
import { useChangesetPlan } from '@/composables/useChangesetPlan'
import { itemTitle } from '@/lib/item'
import { useUiStore } from '@/stores/ui'

const ui = useUiStore()
const router = useRouter()
const queryClient = useQueryClient()
const { planChangeset } = useChangesetPlan()
const librariesQuery = useLibrariesQuery()
const libraries = computed(() => librariesQuery.data.value?.items ?? [])

const libraryItems = useQueries({
  queries: () =>
    libraries.value.map((library) => ({
      queryKey: ['home-items', library.id],
      queryFn: () =>
        apiRequest<PageOf<ItemSummaryDTO>>('/api/items', {
          query: { library_id: library.id, page_size: 8 },
        }),
      enabled: libraries.value.length > 0,
      staleTime: 15_000,
    })),
})

function itemsFor(index: number): ItemSummaryDTO[] {
  return libraryItems.value[index]?.data?.items ?? []
}

const recentItems = computed(() =>
  libraryItems.value
    .flatMap((result) => result.data?.items ?? [])
    .sort((left, right) => right.updated_at.localeCompare(left.updated_at))
    .slice(0, 10),
)

function addLibrary(): void {
  ui.openLibraryWizard()
}

function openItem(item: ItemSummaryDTO): void {
  void router.push({ name: 'item', params: { itemId: item.id } })
}

function openLibrary(libraryId: string): void {
  void router.push({ name: 'library', params: { libraryId } })
}

async function startItemAction(
  action: 'scan' | 'rescrape',
  item: ItemSummaryDTO,
): Promise<void> {
  try {
    const run = await apiRequest<RunAcceptedDTO>(
      `/api/items/${item.id}/${action}`,
      { method: 'POST' },
    )
    ui.pushToast(action === 'scan' ? '已开始扫描本条目' : '已开始重新刮削', 'info')
    await router.push({ name: 'activity', query: { run: run.id } })
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '操作失败', 'danger')
  }
}

async function planItem(item: ItemSummaryDTO): Promise<void> {
  const changeset = await planChangeset(item.library_id, [item.id])
  if (!changeset) return
  ui.pushToast('变更单已生成', 'success')
  await router.push({
    name: 'review',
    params: { libraryId: item.library_id, changesetId: changeset.id },
  })
}

async function ignoreItem(item: ItemSummaryDTO): Promise<void> {
  try {
    await apiRequest(`/api/items/${item.id}/ignore`, { method: 'POST' })
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['items'] }),
      queryClient.invalidateQueries({ queryKey: ['libraries'] }),
    ])
    ui.pushToast('已忽略条目', 'success')
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '忽略失败', 'danger')
  }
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
          await Promise.all([
            queryClient.invalidateQueries({ queryKey: ['items'] }),
            queryClient.invalidateQueries({ queryKey: ['libraries'] }),
            queryClient.invalidateQueries({ queryKey: ['home-items'] }),
          ])
          ui.pushToast(`已删除 ${result.deleted_items} 个条目的数据库缓存`, 'success')
        } catch (error) {
          ui.pushToast(error instanceof Error ? error.message : '删除数据库缓存失败', 'danger')
        }
      })()
    },
  })
}

function handleAction(payload: { type: string; item: ItemSummaryDTO }): void {
  const { type, item } = payload
  if (type === 'open') openItem(item)
  else if (type === 'scan') void startItemAction('scan', item)
  else if (type === 'rescrape') void startItemAction('rescrape', item)
  else if (type === 'plan') void planItem(item)
  else if (type === 'clearCache') clearItemCache(item)
  else if (type === 'ignore') void ignoreItem(item)
  else if (type === 'rename') {
    void router.push({ name: 'item', params: { itemId: item.id } })
  }
}
</script>

<template>
  <div class="mx-auto max-w-[1600px] px-[max(16px,env(safe-area-inset-left,0px))] pb-16 pt-7">
    <section class="mb-8">
      <div class="mb-4 flex items-end justify-between gap-4">
        <div>
          <p class="eyebrow">媒体库</p>
          <h1 class="text-3xl font-bold leading-tight">我的媒体库</h1>
          <p class="mt-1 text-xs text-base-content/40">
            以媒体库为中心浏览与整理。
          </p>
        </div>
        <button class="btn btn-outline btn-sm gap-1.5" type="button" @click="addLibrary">
          <Icon name="plus" :size="16" /> 添加媒体库
        </button>
      </div>

      <div v-if="librariesQuery.isPending.value" class="flex items-center gap-2 py-16 text-sm text-base-content/50">
        <span class="loading loading-spinner loading-sm"></span> 加载媒体库…
      </div>
      <div
        v-else-if="!libraries.length"
        class="flex flex-col items-center py-6"
      >
        <EmptyState
          title="还没有媒体库"
          text="添加一个媒体库，开始整理你的影视文件。"
        >
          <template #icon><Icon name="film" :size="24" /></template>
          <button class="btn btn-primary btn-sm" type="button" @click="addLibrary">
            <Icon name="plus" :size="14" /> 添加媒体库
          </button>
        </EmptyState>
      </div>
      <div
        v-else
        class="grid grid-cols-[repeat(auto-fill,minmax(260px,1fr))] gap-4 max-sm:grid-cols-1"
      >
        <LibraryCard
          v-for="(library, index) in libraries"
          :key="library.id"
          :library="library"
          :items="itemsFor(index)"
        />
      </div>
    </section>

    <template v-if="libraries.length">
      <PosterRow
        title="最近入库"
        subtitle="跨媒体库最近发现的条目"
        :items="recentItems"
        :libraries="libraries"
        @see-all="ui.openSearch()"
        @open="openItem"
        @action="handleAction"
      />
      <PosterRow
        v-for="(library, index) in libraries"
        :key="library.id"
        :title="`最近添加到 ${library.name}`"
        :subtitle="`${itemsFor(index).length} 个示例条目 · 共 ${library.stats.item_count.toLocaleString('zh-CN')} 个`"
        :items="itemsFor(index)"
        :library="library"
        @see-all="openLibrary(library.id)"
        @open="openItem"
        @action="handleAction"
      />
    </template>
  </div>
</template>
