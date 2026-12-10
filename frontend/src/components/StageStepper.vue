<script setup lang="ts">
import { computed } from 'vue'

import Icon from '@/components/Icon.vue'

const props = defineProps<{ stage: string | null; status: string }>()

const stages = [
  { key: 'scan', label: '扫描' },
  { key: 'parse', label: '解析' },
  { key: 'scrape', label: '刮削' },
  { key: 'done', label: '完成' },
] as const

const activeIndex = computed(() =>
  Math.max(
    0,
    stages.findIndex((stage) => stage.key === props.stage),
  ),
)
const running = computed(
  () => props.status === 'queued' || props.status === 'running',
)
const failed = computed(
  () => props.status === 'failed' || props.status === 'cancelled' || props.status === 'interrupted',
)

function stateFor(index: number): 'done' | 'active' | 'fail' | '' {
  if (props.status === 'completed') return 'done'
  if (failed.value) {
    return index < activeIndex.value ? 'done' : index === activeIndex.value ? 'fail' : ''
  }
  if (!running.value) return index === activeIndex.value ? 'done' : ''
  if (index < activeIndex.value) return 'done'
  if (index === activeIndex.value) return 'active'
  return ''
}
</script>

<template>
  <div class="flex items-start gap-0 overflow-x-auto pb-2 pt-1 [scrollbar-width:none]">
    <div
      v-for="(stage, index) in stages"
      :key="stage.key"
      class="relative flex min-w-[72px] flex-1 flex-col items-center gap-1.5 md:min-w-[86px]"
    >
      <div
        class="relative z-10 flex h-[23px] w-[23px] items-center justify-center rounded-full border text-[10px]"
        :class="{
          'border-success/50 bg-success/15 text-success': stateFor(index) === 'done',
          'border-primary bg-primary/18 text-primary shadow-[0_0_0_4px_rgba(0,164,220,0.1)]': stateFor(index) === 'active',
          'border-error bg-error/15 text-error': stateFor(index) === 'fail',
          'border-white/15 bg-base-200 text-base-content/40': !stateFor(index),
        }"
      >
        <Icon v-if="stateFor(index) === 'done'" name="check" :size="12" />
        <template v-else>{{ index + 1 }}</template>
      </div>
      <span
        class="whitespace-nowrap text-center text-[10.5px]"
        :class="stateFor(index) === 'active' ? 'text-base-content' : 'text-base-content/40'"
      >
        {{ stage.label }}
      </span>
      <span
        v-if="index < stages.length - 1"
        class="absolute left-1/2 top-[11px] h-px w-full bg-white/15"
        aria-hidden="true"
      ></span>
    </div>
  </div>
</template>
