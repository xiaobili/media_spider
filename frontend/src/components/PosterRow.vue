<script setup lang="ts">
import { useTemplateRef } from 'vue'

import type { ItemSummaryDTO, LibraryDTO } from '@/api/types'
import Icon from '@/components/Icon.vue'
import PosterCard from '@/components/PosterCard.vue'

defineProps<{
  title: string
  subtitle?: string
  items: ItemSummaryDTO[]
  library?: LibraryDTO
  libraries?: LibraryDTO[]
}>()

const emit = defineEmits<{
  seeAll: []
  open: [item: ItemSummaryDTO]
  action: [payload: { type: string; item: ItemSummaryDTO }]
}>()

const scroller = useTemplateRef<HTMLDivElement>('scroller')

function scroll(direction: number): void {
  const element = scroller.value
  if (!element) return
  element.scrollBy({
    left: direction * Math.min(600, element.clientWidth * 0.8),
    behavior: 'smooth',
  })
}
</script>

<template>
  <section class="mb-7">
    <div class="mb-2.5 flex items-end justify-between gap-3">
      <div>
        <h2 class="text-[19px] font-semibold leading-tight">{{ title }}</h2>
        <p v-if="subtitle" class="mt-0.5 text-[11.5px] text-base-content/40">
          {{ subtitle }}
        </p>
      </div>
      <button class="link-btn" type="button" @click="emit('seeAll')">
        查看全部 <Icon name="chevronRight" :size="14" />
      </button>
    </div>
    <div class="group/row relative">
      <button
        class="absolute left-[-8px] top-[32%] z-[4] flex h-13 w-8.5 items-center justify-center rounded-lg border border-white/15 bg-[rgba(17,21,27,0.9)] text-base-content opacity-0 backdrop-blur-[10px] transition group-hover/row:opacity-100 max-sm:hidden"
        type="button"
        aria-label="向左滚动"
        @click="scroll(-1)"
      >
        <Icon name="chevronRight" :size="18" class="rotate-180" />
      </button>
      <div
        ref="scroller"
        class="flex gap-3.5 overflow-x-auto scroll-smooth pb-2.5 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
      >
        <PosterCard
          v-for="item in items"
          :key="item.id"
          :item="item"
          :library="library"
          :libraries="libraries"
          @open="emit('open', $event)"
          @action="emit('action', $event)"
        />
        <div
          v-if="!items.length"
          class="w-[min(430px,84vw)] shrink-0 rounded-[14px] border border-dashed border-white/15 bg-white/[0.015] p-5 text-xs text-base-content/40"
        >
          还没有条目。运行识别后，这里会出现最近入库的内容。
        </div>
      </div>
      <button
        class="absolute right-[-8px] top-[32%] z-[4] flex h-13 w-8.5 items-center justify-center rounded-lg border border-white/15 bg-[rgba(17,21,27,0.9)] text-base-content opacity-0 backdrop-blur-[10px] transition group-hover/row:opacity-100 max-sm:hidden"
        type="button"
        aria-label="向右滚动"
        @click="scroll(1)"
      >
        <Icon name="chevronRight" :size="18" />
      </button>
    </div>
  </section>
</template>

<style scoped>
.link-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 4px;
  font-size: 12.5px;
  font-weight: 600;
  color: rgba(242, 245, 249, 0.6);
}

.link-btn:hover {
  color: #00a4dc;
}
</style>
