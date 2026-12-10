<script setup lang="ts">
import { computed, shallowRef, useTemplateRef, watch } from 'vue'
import { useQueries } from '@tanstack/vue-query'
import { useRouter } from 'vue-router'

import { apiRequest } from '@/api/client'
import { useLibrariesQuery } from '@/api/queries'
import type { ItemSummaryDTO, PageOf } from '@/api/types'
import Icon from '@/components/Icon.vue'
import PosterArt from '@/components/PosterArt.vue'
import { useDebounce } from '@/composables/useDebounce'
import { itemSubtitle, itemTitle, kindLabel } from '@/lib/item'
import { useUiStore } from '@/stores/ui'

const ui = useUiStore()
const router = useRouter()
const librariesQuery = useLibrariesQuery()
const libraries = computed(() => librariesQuery.data.value?.items ?? [])
const query = shallowRef('')
const debouncedQuery = useDebounce(query, 250)
const input = useTemplateRef<HTMLInputElement>('searchInput')

const results = useQueries({
  queries: () =>
    libraries.value.map((library) => ({
      queryKey: ['search', library.id, debouncedQuery.value],
      queryFn: () =>
        apiRequest<PageOf<ItemSummaryDTO>>('/api/items', {
          query: {
            library_id: library.id,
            q: debouncedQuery.value,
            page_size: 18,
          },
        }),
      enabled: debouncedQuery.value.trim().length >= 2,
      staleTime: 10_000,
    })),
})

const groups = computed(() =>
  libraries.value
    .map((library, index) => ({
      library,
      items: results.value[index]?.data?.items ?? [],
    }))
    .filter((group) => group.items.length > 0),
)

const busy = computed(() =>
  results.value.some((result) => result.isFetching),
)

function close(): void {
  ui.closeSearch()
}

function chooseRecent(value: string): void {
  query.value = value
  input.value?.focus()
}

function openItem(item: ItemSummaryDTO): void {
  close()
  void router.push({ name: 'item', params: { itemId: item.id } })
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') close()
}

watch(
  () => ui.searchOpen,
  (open) => {
    if (!open) return
    query.value = ''
    requestAnimationFrame(() => input.value?.focus())
  },
)
</script>

<template>
  <Teleport to="body">
    <div
      v-if="ui.searchOpen"
      class="fixed inset-0 z-[72] flex items-start justify-center bg-[rgba(4,6,9,0.72)] px-4 pb-6 pt-[8vh] backdrop-blur-[7px] max-sm:p-0"
      @click.self="close"
      @keydown="onKeydown"
    >
      <section
        class="max-h-[84dvh] w-[min(780px,100%)] overflow-auto rounded-[18px] border border-white/15 bg-base-200 p-3.5 shadow-2xl max-sm:h-full max-sm:max-h-none max-sm:rounded-none max-sm:border-0"
        role="dialog"
        aria-modal="true"
        aria-label="搜索"
      >
        <div class="flex items-center gap-2 border-b border-white/8 px-1 pb-2.5">
          <Icon name="search" :size="20" class="text-base-content/40" />
          <input
            ref="searchInput"
            v-model="query"
            class="min-w-0 flex-1 bg-transparent text-base outline-none placeholder:text-base-content/30"
            placeholder="搜索标题、原名或文件名…"
            aria-label="搜索条目"
          />
          <button class="btn btn-ghost btn-sm btn-square" type="button" aria-label="关闭搜索" @click="close">
            <Icon name="close" :size="18" />
          </button>
        </div>

        <div v-if="query.trim().length < 2" class="flex flex-col gap-2 px-1 py-4">
          <div class="text-[11px] font-bold uppercase tracking-[0.06em] text-base-content/40">
            最近搜索
          </div>
          <div class="flex flex-wrap gap-1.5">
            <button
              v-for="term in ['沙丘', '芙莉莲', '繁花']"
              :key="term"
              class="rounded-full border border-white/8 bg-base-200 px-2.5 py-1 text-[11.5px] font-semibold text-base-content/50 hover:border-white/15 hover:text-base-content/70"
              type="button"
              @click="chooseRecent(term)"
            >
              {{ term }}
            </button>
          </div>
          <p class="text-xs text-base-content/40">输入至少 2 个字符开始搜索。范围：本地媒体库条目。</p>
        </div>

        <div v-else-if="busy && !groups.length" class="flex items-center justify-center gap-2 py-14 text-sm text-base-content/50">
          <span class="loading loading-spinner loading-sm"></span> 搜索中…
        </div>

        <div v-else-if="!groups.length" class="flex flex-col items-center gap-2 py-14 text-center">
          <Icon name="search" :size="24" class="text-base-content/30" />
          <h3 class="text-base font-semibold">没有找到匹配的条目</h3>
          <p class="text-xs text-base-content/40">试试更短的关键词，或关闭搜索后浏览媒体库。</p>
        </div>

        <div v-else class="pt-3">
          <section v-for="group in groups" :key="group.library.id" class="mb-4">
            <div class="mb-2 flex items-center gap-2 text-[11.5px] font-bold text-base-content/60">
              {{ group.library.name }}
              <span class="rounded-full bg-base-300 px-1.5 text-[10px] text-base-content/40">
                {{ group.items.length }}
              </span>
            </div>
            <div class="grid grid-cols-[repeat(auto-fill,minmax(112px,1fr))] gap-x-2.5 gap-y-3">
              <button
                v-for="item in group.items"
                :key="item.id"
                class="min-w-0 text-left"
                type="button"
                @click="openItem(item)"
              >
                <PosterArt
                  :item-id="item.id"
                  :title="itemTitle(item)"
                  :poster-url="item.poster_url"
                  :kind-label="kindLabel(item, group.library)"
                />
                <div class="mt-1 line-clamp-2 text-[11.5px] font-semibold leading-snug">
                  {{ itemTitle(item) }}
                </div>
                <div class="truncate text-[10.5px] text-base-content/40">
                  {{ itemSubtitle(item) }}
                </div>
              </button>
            </div>
          </section>
        </div>
      </section>
    </div>
  </Teleport>
</template>
