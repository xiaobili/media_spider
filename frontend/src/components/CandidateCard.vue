<script setup lang="ts">
import type { CandidateDTO } from '@/api/types'
import { confidenceClass } from '@/lib/format'

defineProps<{ candidate: CandidateDTO; selected?: boolean }>()
const emit = defineEmits<{ choose: [candidate: CandidateDTO] }>()
</script>

<template>
  <article
    class="flex items-start gap-3.5 rounded-xl border bg-base-200 p-3.5"
    :class="selected ? 'border-primary/55 bg-primary/[0.06]' : 'border-white/8'"
  >
    <div
      class="flex aspect-[2/3] w-[58px] shrink-0 items-end justify-end overflow-hidden rounded-[7px] bg-gradient-to-br from-[#1f2d3a] to-[#2f6f8f] p-1.5"
    >
      <span class="text-[34px] font-bold leading-none text-white/25">
        {{ (candidate.title || '?').slice(0, 1) }}
      </span>
    </div>
    <div class="min-w-0 flex-1">
      <div class="text-[13.5px] font-semibold">{{ candidate.title || '—' }}</div>
      <div class="mt-0.5 text-[11px] text-base-content/40">
        {{ candidate.year ?? '—' }} · {{ candidate.provider }} · #{{ candidate.provider_id }}
      </div>
      <p v-if="candidate.reason" class="mt-1.5 text-[11px] text-base-content/50">
        {{ candidate.reason }}
      </p>
    </div>
    <div class="flex shrink-0 flex-col items-end gap-1.5">
      <span class="mono text-[11.5px]" :class="`confidence-${confidenceClass(candidate.score)}`">
        {{ candidate.score }}
      </span>
      <button
        class="btn btn-sm"
        :class="selected ? 'btn-outline' : 'btn-primary'"
        type="button"
        :disabled="selected"
        @click="emit('choose', candidate)"
      >
        {{ selected ? '当前匹配' : '设为匹配' }}
      </button>
    </div>
  </article>
</template>
