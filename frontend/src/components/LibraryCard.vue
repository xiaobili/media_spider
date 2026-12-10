<script setup lang="ts">
import { computed, shallowRef } from 'vue'
import { useRouter } from 'vue-router'

import type { ItemSummaryDTO, LibraryDTO } from '@/api/types'
import Icon from '@/components/Icon.vue'
import { artColors, firstChar } from '@/lib/art'
import { itemTitle, libraryTypeLabel } from '@/lib/item'

const props = defineProps<{
  library: LibraryDTO
  items: ItemSummaryDTO[]
}>()

const router = useRouter()
const cover = computed(() => props.items.slice(0, 4))
const cells = computed(() =>
  Array.from({ length: 4 }, (_value, index) => cover.value[index] ?? null),
)
const failedCovers = shallowRef<Set<string>>(new Set())

function failCover(itemId: string): void {
  failedCovers.value = new Set(failedCovers.value).add(itemId)
}
const reviewCount = computed(() => props.library.stats.review_count)
const typeLabel = computed(() => libraryTypeLabel(props.library.media_type))
const iconName = computed(() =>
  props.library.media_type === 'movie'
    ? 'film'
    : props.library.media_type === 'tv'
      ? 'tv'
      : 'sparkle',
)

function cellStyle(item: ItemSummaryDTO): Record<string, string> {
  const [p1, p2] = artColors(item.id)
  return { '--p1': p1, '--p2': p2 }
}

function open(): void {
  void router.push({ name: 'library', params: { libraryId: props.library.id } })
}

function openReview(event: MouseEvent): void {
  event.stopPropagation()
  void router.push({
    name: 'review',
    params: { libraryId: props.library.id },
  })
}
</script>

<template>
  <article
    class="group relative min-w-0 overflow-hidden rounded-2xl border border-white/8 bg-base-200 transition hover:-translate-y-0.5 hover:border-white/15 hover:shadow-[0_16px_40px_rgba(0,0,0,0.45)]"
  >
    <button
      class="block w-full cursor-pointer text-left"
      type="button"
      :aria-label="`打开 ${library.name}`"
      @click="open"
    >
      <div class="collage grid aspect-[16/8.4] grid-cols-2 grid-rows-2 gap-px bg-base-300">
        <template v-if="cover.length">
          <div
            v-for="(item, index) in cells"
            :key="item?.id ?? `empty-${index}`"
            class="collage-cell relative flex min-w-0 items-end overflow-hidden p-2"
            :class="{ 'collage-empty': !item }"
            :style="item ? cellStyle(item) : undefined"
          >
            <template v-if="item">
              <img
                v-if="item.poster_url && !failedCovers.has(item.id)"
                :src="item.poster_url"
                :alt="itemTitle(item)"
                class="absolute inset-0 h-full w-full object-cover"
                loading="lazy"
                @error="failCover(item.id)"
              />
              <span class="relative text-xl font-bold text-white/55">{{ firstChar(itemTitle(item)) }}</span>
            </template>
            <Icon v-else :name="iconName" :size="20" class="m-auto text-white/10" />
          </div>
        </template>
        <template v-else>
          <div
            v-for="index in 4"
            :key="index"
            class="flex items-center justify-center bg-[radial-gradient(100%_100%_at_30%_20%,rgba(0,164,220,0.18),transparent_60%),#171c24] text-base-content/30"
          >
            <Icon :name="iconName" :size="24" />
          </div>
        </template>
      </div>
      <div class="pointer-events-none absolute inset-0 bg-gradient-to-b from-transparent via-transparent to-[rgba(8,10,14,0.92)]"></div>
      <div class="pointer-events-none absolute inset-x-3.5 bottom-3 flex flex-col gap-0.5">
        <div class="text-[17px] font-bold tracking-tight [text-shadow:0_2px_12px_rgba(0,0,0,0.6)]">
          {{ library.name }}
        </div>
        <div class="text-[11.5px] text-base-content/60">
          {{ typeLabel }} · {{ library.stats.item_count.toLocaleString('zh-CN') }} 个条目
        </div>
      </div>
    </button>

    <button
      v-if="reviewCount > 0"
      class="badge badge-sm tone-amber absolute left-2.5 top-2.5 z-10 border"
      type="button"
      :aria-label="`查看 ${library.name} 的 ${reviewCount} 个待审核条目`"
      @click="openReview"
    >
      待审核 {{ reviewCount }}
    </button>
    <span
      v-else-if="library.stats.item_count === 0"
      class="badge badge-sm tone-neutral absolute left-2.5 top-2.5 z-10 border"
    >
      未扫描
    </span>
  </article>
</template>

<style scoped>
.collage-cell {
  background:
    radial-gradient(100% 80% at 20% 10%, rgba(255, 255, 255, 0.16), transparent 60%),
    linear-gradient(145deg, var(--p1), var(--p2));
}

.collage-empty {
  background: #171c24;
}
</style>
