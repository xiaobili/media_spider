<script setup lang="ts">
import type { RunDTO } from '@/api/types'
import Icon from '@/components/Icon.vue'

defineProps<{ run: RunDTO; percent: number }>()
const emit = defineEmits<{ view: []; cancel: [] }>()

const STAGE_LABELS: Record<string, string> = {
  queued: '排队',
  scan: '扫描',
  parse: '解析',
  scrape: '刮削',
  done: '识别完成',
}
</script>

<template>
  <div class="flex flex-wrap items-center gap-2.5 rounded-[10px] border border-primary/24 bg-primary/[0.07] px-2.5 py-2 text-xs text-[#a9e8ff]">
    <span class="loading loading-spinner loading-xs"></span>
    <span>{{ run.scan_mode === 'full' ? '全量' : '增量' }} · {{ STAGE_LABELS[run.stage ?? ''] ?? run.stage }} {{ percent }}%</span>
    <progress class="progress progress-primary h-1.5 min-w-[110px] flex-1" :value="percent" max="100"></progress>
    <button class="link-btn" type="button" @click="emit('view')">查看详情</button>
    <button class="link-btn" type="button" @click="emit('cancel')">取消</button>
  </div>
</template>

<style scoped>
.link-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-size: 12.5px;
  font-weight: 600;
  color: rgba(242, 245, 249, 0.6);
}

.link-btn:hover {
  color: #00a4dc;
}
</style>
