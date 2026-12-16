<script setup lang="ts">
import { shallowRef, watch } from 'vue'

import type { ChangeOpDTO } from '@/api/types'
import StatusBadge from '@/components/StatusBadge.vue'
import { opLabel } from '@/lib/changeset'
import { confidenceClass } from '@/lib/format'

const props = defineProps<{ op: ChangeOpDTO; selected: boolean }>()
const emit = defineEmits<{
  toggle: [op: ChangeOpDTO, selected: boolean]
  save: [op: ChangeOpDTO, target: string]
}>()

const draft = shallowRef(props.op.target_path ?? '')

watch(
  () => props.op.target_path,
  (value) => {
    draft.value = value ?? ''
  },
)

function commit(): void {
  if (draft.value.trim() && draft.value !== props.op.target_path) {
    emit('save', props.op, draft.value.trim())
  }
}

const gateLabels: Record<string, string> = {
  auto: '自动',
  review: '审核',
  suspect: '疑似',
}
</script>

<template>
  <article
    class="rounded-[10px] border p-2.5"
    :class="selected ? 'border-primary/28 bg-primary/[0.05]' : 'border-white/8 bg-white/[0.012]'"
  >
    <div class="flex items-start gap-2.5">
      <input
        class="checkbox checkbox-primary checkbox-sm mt-0.5"
        type="checkbox"
        :checked="selected"
        :disabled="op.status === 'undone'"
        :aria-label="`选择操作 ${opLabel(op)}`"
        @change="emit('toggle', op, ($event.target as HTMLInputElement).checked)"
      />
      <div class="min-w-0 flex-1">
        <div class="mb-1 flex flex-wrap items-center gap-1.5">
          <span class="text-[10px] font-bold uppercase tracking-[0.06em] text-primary">
            {{ opLabel(op) }}
          </span>
          <span class="mono text-[11.5px]" :class="`confidence-${confidenceClass(op.confidence)}`">
            {{ op.confidence ?? '—' }}
          </span>
          <span
            v-if="op.gate"
            class="rounded-full border border-white/8 bg-base-300 px-1.5 text-[10px] text-base-content/40"
          >
            {{ gateLabels[op.gate] ?? op.gate }}
          </span>
          <StatusBadge :status="op.status === 'applied' ? 'applied_cs' : op.status" />
        </div>

        <div class="mono flex flex-wrap items-center gap-1.5 text-[10.5px] text-base-content/60">
          <span class="break-all">{{ op.source_path ?? '—' }}</span>
          <span>→</span>
          <input
            v-if="op.status !== 'applied' && op.status !== 'undone'"
            v-model="draft"
            class="min-w-[160px] flex-1 rounded-md border border-white/8 bg-[#0b0e13] px-1.5 py-1 font-mono text-[10.5px] outline-none focus:border-primary/55"
            :aria-label="`${opLabel(op)} 目标路径`"
            @blur="commit"
            @keydown.enter.prevent="commit"
          />
          <span v-else class="break-all">{{ op.target_path ?? '—' }}</span>
        </div>
        <p v-if="op.reason" class="mt-1 text-[11px] text-base-content/40">{{ op.reason }}</p>
        <p v-if="op.error" class="mt-1 text-[11px] text-error">{{ op.error }}</p>
      </div>
    </div>
  </article>
</template>
