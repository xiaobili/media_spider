<script setup lang="ts">
import type { RunStatsDTO } from '@/api/types'

defineProps<{ stats: RunStatsDTO }>()

const cells = [
  ['scanned', '扫描条目'],
  ['processed', '处理条目'],
  ['skipped', '跳过未变化'],
  ['missing', '标记缺失'],
  ['merged', '重命名合并'],
] as const
</script>

<template>
  <div class="grid grid-cols-[repeat(auto-fit,minmax(105px,1fr))] gap-2">
    <div
      v-for="[key, label] in cells"
      :key="key"
      class="rounded-[9px] border border-white/8 bg-white/[0.025] px-2.5 py-2"
    >
      <div class="text-[17px] font-bold leading-tight tabular-nums">
        {{ stats[key].toLocaleString('zh-CN') }}
      </div>
      <div class="mt-0.5 text-[10px] text-base-content/40">{{ label }}</div>
    </div>
  </div>
</template>
