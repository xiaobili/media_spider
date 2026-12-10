<script setup lang="ts">
import Icon from '@/components/Icon.vue'
import type { LibraryFilter, LibrarySort } from '@/lib/library'

defineProps<{
  filter: LibraryFilter
  q: string
  sort: LibrarySort
  view: 'grid' | 'list'
  selectionMode: boolean
}>()

const emit = defineEmits<{
  'update:filter': [filter: LibraryFilter]
  'update:q': [value: string]
  'update:sort': [value: LibrarySort]
  'update:view': [value: 'grid' | 'list']
  toggleSelection: []
}>()

const filters: Array<[LibraryFilter, string]> = [
  ['all', '全部'],
  ['needs_review', '待审核'],
  ['planned', '待应用'],
  ['failed', '失败'],
  ['missing', '源缺失'],
  ['applied', '已整理'],
  ['ignored', '已忽略'],
]
</script>

<template>
  <div class="mb-4">
    <div class="flex flex-wrap items-center gap-2">
      <label
        class="flex h-9 min-w-[210px] max-w-[340px] flex-1 items-center gap-2 rounded-lg border border-white/8 bg-base-200 px-2.5 focus-within:border-primary/55 focus-within:ring-3 focus-within:ring-primary/10"
      >
        <Icon name="search" :size="15" class="text-base-content/40" />
        <input
          class="min-w-0 flex-1 bg-transparent text-xs outline-none placeholder:text-base-content/30"
          :value="q"
          placeholder="搜索本库标题、文件名…"
          aria-label="搜索本库"
          @input="emit('update:q', ($event.target as HTMLInputElement).value)"
        />
      </label>

      <select
        class="select select-sm h-9 w-[132px] border-white/8 bg-base-200 text-xs"
        :value="sort"
        aria-label="排序"
        @change="emit('update:sort', ($event.target as HTMLSelectElement).value as LibrarySort)"
      >
        <option value="recent">最近更新</option>
        <option value="title">标题 A–Z</option>
        <option value="year">年份新→旧</option>
        <option value="confidence">置信度低→高</option>
      </select>

      <div class="inline-flex overflow-hidden rounded-lg border border-white/8">
        <button
          class="flex h-8.5 w-9 items-center justify-center border-0"
          :class="view === 'grid' ? 'bg-base-300 text-base-content' : 'bg-base-200 text-base-content/40'"
          type="button"
          aria-label="海报视图"
          @click="emit('update:view', 'grid')"
        >
          <Icon name="grid" :size="16" />
        </button>
        <button
          class="flex h-8.5 w-9 items-center justify-center border-0 border-l border-white/8"
          :class="view === 'list' ? 'bg-base-300 text-base-content' : 'bg-base-200 text-base-content/40'"
          type="button"
          aria-label="列表视图"
          @click="emit('update:view', 'list')"
        >
          <Icon name="list" :size="16" />
        </button>
      </div>

      <button class="btn btn-outline btn-sm" type="button" @click="emit('toggleSelection')">
        {{ selectionMode ? '完成选择' : '选择' }}
      </button>
    </div>

    <div class="mt-2.5 flex flex-wrap gap-1.5" role="group" aria-label="状态筛选">
      <button
        v-for="[key, label] in filters"
        :key="key"
        class="rounded-full border px-2.5 py-1 text-[11.5px] font-semibold"
        :class="filter === key ? 'border-primary/40 bg-primary/13 text-[#8fe0ff]' : 'border-white/8 bg-base-200 text-base-content/40 hover:border-white/15 hover:text-base-content/60'"
        type="button"
        @click="emit('update:filter', key)"
      >
        {{ label }}
      </button>
    </div>
  </div>
</template>
