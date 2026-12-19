<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, shallowRef } from 'vue'

import type { LibraryDTO } from '@/api/types'
import Icon from '@/components/Icon.vue'
import { formatDateTime, statusLabel } from '@/lib/format'
import { libraryTypeLabel } from '@/lib/item'

const props = defineProps<{
  library: LibraryDTO
  endpointName?: string
}>()

const emit = defineEmits<{
  startRun: [mode: 'incremental' | 'full']
  test: []
  edit: []
  delete: []
  clearCache: []
  openReview: []
}>()

const runMenu = shallowRef(false)
const moreMenu = shallowRef(false)

const lastRun = computed(() =>
  props.library.stats.last_run_at
    ? formatDateTime(props.library.stats.last_run_at)
    : '尚未运行',
)
const stats = computed(() => props.library.stats)

function closeMenus(event: MouseEvent): void {
  const target = event.target
  if (target instanceof Element && target.closest('[data-library-menu]')) return
  runMenu.value = false
  moreMenu.value = false
}

onMounted(() => document.addEventListener('click', closeMenus))
onBeforeUnmount(() => document.removeEventListener('click', closeMenus))
</script>

<template>
  <header class="mb-3">
    <button class="mb-2.5 inline-flex items-center gap-1.5 text-xs font-semibold text-base-content/60 hover:text-primary" type="button" @click="$router.push({ name: 'home' })">
      <Icon name="arrowLeft" :size="16" /> 首页
    </button>
    <div class="flex flex-wrap items-start justify-between gap-4">
      <div>
        <h1 class="text-[28px] font-bold leading-tight">{{ library.name }}</h1>
        <div class="mt-1 flex flex-wrap items-center gap-2 text-xs text-base-content/40">
          <span class="chip">{{ libraryTypeLabel(library.media_type) }}</span>
          <span>{{ endpointName ?? '端点' }}</span>
        </div>
        <div class="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-base-content/40">
          <span>{{ stats.item_count.toLocaleString('zh-CN') }} 个条目</span>
          <span>·</span>
          <button class="hover:text-primary" type="button" @click="emit('openReview')">
            {{ stats.review_count }} 待审核
          </button>
          <span>·</span>
          <span>上次整理 {{ lastRun }}</span>
          <span v-if="stats.last_run_status" class="chip">
            {{ statusLabel(stats.last_run_status) }}
          </span>
        </div>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <div class="relative" data-library-menu>
          <div class="inline-flex">
            <button
              class="btn btn-primary rounded-r-none"
              type="button"
              @click="emit('startRun', 'incremental')"
            >
              <Icon name="play" :size="15" /> 增量识别
            </button>
            <button
              class="btn btn-primary rounded-l-none border-l border-black/20 px-2"
              type="button"
              aria-label="选择扫描模式"
              :aria-expanded="runMenu"
              @click.stop="runMenu = !runMenu"
            >
              <Icon name="chevronDown" :size="14" />
            </button>
          </div>
          <div
            v-if="runMenu"
            class="absolute left-0 top-[calc(100%+8px)] z-40 min-w-[220px] rounded-xl border border-white/15 bg-base-200 p-1.5 shadow-2xl"
            @click.stop
          >
            <button class="menu-row" type="button" @click="runMenu = false; emit('startRun', 'incremental')">
              <Icon name="refresh" :size="15" />
              <span class="flex-1 whitespace-nowrap">增量识别</span>
              <span class="text-[10px] text-base-content/40">仅处理变化</span>
            </button>
            <button class="menu-row" type="button" @click="runMenu = false; emit('startRun', 'full')">
              <Icon name="folder" :size="15" />
              <span class="flex-1 whitespace-nowrap">全量识别</span>
              <span class="text-[10px] text-base-content/40">全部重新处理</span>
            </button>
          </div>
        </div>

        <div class="relative" data-library-menu>
          <button
            class="btn btn-ghost btn-square"
            type="button"
            aria-label="媒体库操作"
            :aria-expanded="moreMenu"
            @click.stop="moreMenu = !moreMenu"
          >
            <Icon name="more" :size="20" />
          </button>
          <div
            v-if="moreMenu"
            class="absolute right-0 top-[calc(100%+8px)] z-40 min-w-[190px] rounded-xl border border-white/15 bg-base-200 p-1.5 shadow-2xl"
            @click.stop
          >
            <button class="menu-row" type="button" @click="moreMenu = false; emit('edit')">
              <Icon name="edit" :size="15" /> 编辑媒体库
            </button>
            <button class="menu-row" type="button" @click="moreMenu = false; emit('test')">
              <Icon name="link" :size="15" /> 测试连接
            </button>
            <button class="menu-row" type="button" @click="moreMenu = false; emit('clearCache')">
              <Icon name="trash" :size="15" /> 删除数据库缓存
            </button>
            <div class="my-1 h-px bg-white/8"></div>
            <button class="menu-row text-error" type="button" @click="moreMenu = false; emit('delete')">
              <Icon name="trash" :size="15" /> 删除媒体库
            </button>
          </div>
        </div>
      </div>
    </div>
  </header>
</template>

<style scoped>
.chip {
  display: inline-flex;
  align-items: center;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.08);
  background: #171c24;
  padding: 2px 8px;
  font-size: 11px;
  font-weight: 600;
  color: rgba(242, 245, 249, 0.6);
}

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
