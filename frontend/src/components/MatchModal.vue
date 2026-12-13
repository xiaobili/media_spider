<script setup lang="ts">
import { shallowRef, watch } from 'vue'

import type {
  CandidateDTO,
  ItemDetailDTO,
  MatchChoice,
  ProviderSearchResultDTO,
} from '@/api/types'
import CandidateCard from '@/components/CandidateCard.vue'
import Icon from '@/components/Icon.vue'

const props = defineProps<{
  open: boolean
  item: ItemDetailDTO | null
  candidates: CandidateDTO[]
  searchResults: ProviderSearchResultDTO[]
  searching: boolean
  searchError: string | null
  searchQuery: string | null
}>()

const emit = defineEmits<{
  close: []
  search: [query: string]
  choose: [choice: MatchChoice]
}>()

const keyword = shallowRef('')

watch(
  () => props.open,
  (open) => {
    if (!open) keyword.value = ''
  },
)

function submit(): void {
  const value = keyword.value.trim()
  if (!value || props.searching) return
  emit('search', value)
}
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="fixed inset-0 z-[85] flex items-center justify-center bg-[rgba(4,6,9,0.72)] p-5 backdrop-blur-[6px]"
      @click.self="emit('close')"
    >
      <section
        class="max-h-[calc(100dvh-40px)] w-[min(760px,100%)] overflow-auto rounded-[18px] border border-white/15 bg-base-200 shadow-2xl"
        role="dialog"
        aria-modal="true"
        aria-labelledby="match-title"
      >
        <header class="flex items-center justify-between gap-3 px-5 pb-3 pt-4">
          <h2 id="match-title" class="text-lg font-semibold">手动匹配</h2>
          <button class="btn btn-ghost btn-sm btn-square" type="button" aria-label="关闭" @click="emit('close')">
            <Icon name="close" :size="18" />
          </button>
        </header>
        <div class="px-5 pb-5">
          <p class="mb-3 text-xs text-base-content/40">
            输入片名搜索，或从下方候选中选择。匹配后会更新识别结果，随后可生成变更单。
          </p>

          <form role="search" class="mb-3 flex gap-2" @submit.prevent="submit">
            <input
              v-model="keyword"
              class="input input-bordered input-sm min-w-0 flex-1"
              type="search"
              aria-label="搜索片名"
              placeholder="输入片名，从数据源搜索"
            />
            <button
              class="btn btn-sm btn-primary"
              type="submit"
              :disabled="searching || !keyword.trim()"
            >
              {{ searching ? '搜索中…' : '搜索' }}
            </button>
          </form>

          <p v-if="searchError" role="alert" class="mb-3 text-xs text-error">
            {{ searchError }}
          </p>
          <p
            v-else-if="searchQuery && !searching && !searchResults.length"
            class="mb-3 text-xs text-base-content/40"
          >
            没有找到匹配条目，换个关键词试试。
          </p>

          <div v-if="searchResults.length" class="mb-4 flex flex-col gap-2.5" aria-label="搜索结果">
            <article
              v-for="result in searchResults"
              :key="`${result.provider}:${result.provider_id}`"
              class="flex items-start gap-3.5 rounded-xl border border-white/8 bg-base-200 p-3.5"
            >
              <img
                v-if="result.poster_url"
                :src="result.poster_url"
                :alt="`${result.title} 海报`"
                class="aspect-[2/3] w-[58px] shrink-0 rounded-[7px] object-cover"
                loading="lazy"
              />
              <div
                v-else
                class="flex aspect-[2/3] w-[58px] shrink-0 items-end justify-end overflow-hidden rounded-[7px] bg-gradient-to-br from-[#1f2d3a] to-[#2f6f8f] p-1.5"
              >
                <span class="text-[34px] font-bold leading-none text-white/25">
                  {{ (result.title || '?').slice(0, 1) }}
                </span>
              </div>
              <div class="min-w-0 flex-1">
                <div class="text-[13.5px] font-semibold">{{ result.title || '—' }}</div>
                <div class="mt-0.5 text-[11px] text-base-content/40">
                  {{ result.year ?? '—' }} · {{ result.provider }} · #{{ result.provider_id }}
                </div>
                <p
                  v-if="result.overview"
                  class="mt-1.5 line-clamp-2 text-[11px] text-base-content/50"
                >
                  {{ result.overview }}
                </p>
              </div>
              <div class="flex shrink-0 flex-col items-end gap-1.5">
                <button class="btn btn-sm btn-primary" type="button" @click="emit('choose', result)">
                  设为匹配
                </button>
              </div>
            </article>
          </div>

          <div v-if="candidates.length" class="flex flex-col gap-2.5">
            <h3 class="text-xs font-semibold text-base-content/50">自动候选</h3>
            <CandidateCard
              v-for="candidate in candidates"
              :key="candidate.id"
              :candidate="candidate"
              :selected="candidate.selected"
              @choose="emit('choose', $event)"
            />
          </div>
          <div
            v-else-if="!searchQuery && !searchResults.length"
            class="rounded-xl border border-dashed border-white/15 px-4 py-10 text-center text-xs text-base-content/40"
          >
            当前条目没有自动候选。可以在上方输入片名手动搜索，或先运行识别 / 重新刮削。
          </div>
        </div>
      </section>
    </div>
  </Teleport>
</template>
