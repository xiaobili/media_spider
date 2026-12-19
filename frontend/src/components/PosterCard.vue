<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, shallowRef, useTemplateRef } from 'vue'

import type { ItemSummaryDTO, LibraryDTO } from '@/api/types'
import Icon from '@/components/Icon.vue'
import PosterArt from '@/components/PosterArt.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import { itemSubtitle, itemTitle, kindLabel } from '@/lib/item'

const props = defineProps<{
  item: ItemSummaryDTO
  library?: LibraryDTO
  libraries?: LibraryDTO[]
  selectionMode?: boolean
  selected?: boolean
}>()

const emit = defineEmits<{
  open: [item: ItemSummaryDTO]
  select: [item: ItemSummaryDTO]
  action: [payload: { type: string; item: ItemSummaryDTO }]
}>()

const card = useTemplateRef<HTMLElement>('card')
const menuOpen = shallowRef(false)
const resolvedLibrary = computed(
  () =>
    props.library ??
    props.libraries?.find((entry) => entry.id === props.item.library_id),
)
const badgeStatuses = new Set([
  'needs_review',
  'planned',
  'failed',
  'missing',
  'rejected',
])
const rating = computed(() =>
  props.item.rating != null && props.item.rating > 0
    ? props.item.rating.toFixed(1)
    : null,
)

function onMainClick(): void {
  if (props.selectionMode) {
    emit('select', props.item)
  } else {
    emit('open', props.item)
  }
}

function run(type: string): void {
  menuOpen.value = false
  emit('action', { type, item: props.item })
}

function onDocumentClick(event: MouseEvent): void {
  if (!menuOpen.value) return
  const target = event.target
  if (target instanceof Node && card.value?.contains(target)) return
  menuOpen.value = false
}

onMounted(() => document.addEventListener('click', onDocumentClick))
onBeforeUnmount(() => document.removeEventListener('click', onDocumentClick))
</script>

<template>
  <article
    ref="card"
    class="group/poster relative w-[168px] min-w-0 max-sm:w-[132px]"
    :class="{ 'z-10': menuOpen }"
  >
    <button
      class="block w-full cursor-pointer text-left"
      type="button"
      :aria-label="`${itemTitle(item)}，${item.year ?? ''}，${kindLabel(item, resolvedLibrary)}${rating ? `，评分 ${rating}` : ''}`"
      @click="onMainClick"
    >
      <div class="relative transition group-hover/poster:-translate-y-0.5 group-hover/poster:shadow-[0_16px_34px_rgba(0,0,0,0.5)]">
        <PosterArt
          :item-id="item.id"
          :title="itemTitle(item)"
          :poster-url="item.poster_url"
          :kind-label="kindLabel(item, resolvedLibrary)"
        />
        <StatusBadge
          v-if="badgeStatuses.has(item.status)"
          :status="item.status"
          class="absolute left-2 top-2 z-[3] !px-1.5 !py-1"
        />
        <span
          v-if="rating"
          class="pointer-events-none absolute bottom-2 right-2 z-[3] inline-flex items-center gap-1 rounded-md border border-white/10 bg-[rgba(8,10,14,0.72)] px-1.5 py-1 text-[10.5px] font-semibold leading-none backdrop-blur-sm"
        >
          <span class="text-warning">★</span>{{ rating }}
        </span>
      </div>
      <div class="px-0.5 pt-1.5">
        <div class="line-clamp-2 text-[12.5px] font-semibold leading-snug">
          {{ itemTitle(item) }}
        </div>
        <div class="mt-0.5 truncate text-[10.5px] text-base-content/40">
          {{ itemSubtitle(item) }}
        </div>
      </div>
    </button>

    <input
      v-if="selectionMode"
      class="checkbox checkbox-primary absolute left-2 top-2 z-[4] h-6 w-6"
      type="checkbox"
      :checked="selected"
      :aria-label="`选择 ${itemTitle(item)}`"
      @change="emit('select', item)"
    />

    <button
      class="absolute right-1.5 top-1.5 z-[3] flex h-7.5 w-7.5 items-center justify-center rounded-lg border border-white/15 bg-[rgba(8,10,14,0.65)] opacity-0 backdrop-blur-sm transition group-hover/poster:opacity-100 focus-visible:opacity-100 max-sm:opacity-100"
      type="button"
      :aria-label="`更多操作：${itemTitle(item)}`"
      @click.stop="menuOpen = !menuOpen"
    >
      <Icon name="more" :size="17" />
    </button>

    <div
      v-if="menuOpen"
      class="absolute right-1 top-10 z-[6] min-w-[160px] rounded-xl border border-white/15 bg-base-200 p-1 shadow-2xl"
      role="menu"
      @click.stop
    >
      <button class="menu-row" type="button" @click="run('open')">
        <Icon name="eye" :size="15" /> 查看详情
      </button>
      <button class="menu-row" type="button" @click="run('scan')">
        <Icon name="folder" :size="15" /> 扫描本条目
      </button>
      <button class="menu-row" type="button" @click="run('rescrape')">
        <Icon name="refresh" :size="15" /> 重新刮削{{ item.kind === 'tv' ? '（整部剧）' : '' }}
      </button>
      <button
        v-if="item.kind !== 'tv'"
        class="menu-row"
        type="button"
        @click="run('rename')"
      >
        <Icon name="scissors" :size="15" /> 重命名
      </button>
      <button class="menu-row" type="button" @click="run('plan')">
        <Icon name="arrowDown" :size="15" /> 生成变更单
      </button>
      <button class="menu-row" type="button" @click="run('clearCache')">
        <Icon name="trash" :size="15" /> 删除数据库缓存
      </button>
      <div class="my-1 h-px bg-white/8"></div>
      <button class="menu-row text-error" type="button" @click="run('ignore')">
        <Icon name="x" :size="15" /> 忽略条目
      </button>
    </div>
  </article>
</template>

<style scoped>
.menu-row {
  display: flex;
  width: 100%;
  align-items: center;
  gap: 8px;
  border-radius: 8px;
  padding: 7px 9px;
  text-align: left;
  font-size: 12.5px;
  color: rgba(242, 245, 249, 0.7);
}

.menu-row:hover {
  background: #1f2631;
  color: #f2f5f9;
}
</style>
