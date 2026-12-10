<script setup lang="ts">
import { nextTick, useTemplateRef, watch } from 'vue'

import type { RunLogEntry } from '@/composables/useRunEvents'

const props = defineProps<{ logs: RunLogEntry[] }>()
const scroller = useTemplateRef<HTMLDivElement>('scroller')

function timeLabel(iso: string): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleTimeString('zh-CN', { hour12: false })
}

watch(
  () => props.logs.length,
  async () => {
    await nextTick()
    if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight
  },
  { immediate: true },
)
</script>

<template>
  <div
    ref="scroller"
    class="max-h-[300px] overflow-auto rounded-[10px] border border-white/8 bg-[#080b0f] p-2.5 font-mono text-[11px] leading-relaxed"
  >
    <div
      v-for="log in logs"
      :key="log.id"
      class="flex gap-2 whitespace-pre-wrap break-words"
    >
      <span class="shrink-0 text-[#5c6978]">{{ timeLabel(log.at) }}</span>
      <span
        class="w-[42px] shrink-0 font-semibold uppercase"
        :class="{
          'text-[#7bd0ee]': log.level === 'info',
          'text-[#ffd27a]': log.level === 'warn',
          'text-[#ff9b9b]': log.level === 'error',
          'text-[#8be7bb]': log.level === 'ok',
        }"
      >
        {{ log.level }}
      </span>
      <span class="min-w-0 text-[#c8d4e2]">{{ log.message }}</span>
    </div>
    <div v-if="!logs.length" class="py-8 text-center text-base-content/30">
      暂无日志。运行开始后 SSE 会推送实时日志。
    </div>
  </div>
</template>
