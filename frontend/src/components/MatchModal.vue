<script setup lang="ts">
import type { CandidateDTO, ItemDetailDTO } from '@/api/types'
import CandidateCard from '@/components/CandidateCard.vue'
import Icon from '@/components/Icon.vue'

defineProps<{
  open: boolean
  item: ItemDetailDTO | null
  candidates: CandidateDTO[]
}>()

const emit = defineEmits<{
  close: []
  choose: [candidate: CandidateDTO]
}>()
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="fixed inset-0 z-[85] flex items-center justify-center bg-[rgba(4,6,9,0.72)] p-5 backdrop-blur-[6px]"
      @click.self="emit('close')"
    >
      <section
        class="max-h-[calc(100dvh-40px)] w-[min(760px,100%)] overflow-auto rounded-[18px] border border-white/15 bg-base-200 shadow-2xl"
        role="dialog"
        aria-modal="true"
        aria-labelledby="match-title"
      >
        <header class="flex items-center justify-between gap-3 px-5 pb-3 pt-4">
          <h2 id="match-title" class="text-lg font-semibold">手动匹配</h2>
          <button class="btn btn-ghost btn-sm btn-square" type="button" aria-label="关闭" @click="emit('close')">
            <Icon name="close" :size="18" />
          </button>
        </header>
        <div class="px-5 pb-5">
          <p class="mb-3 text-xs text-base-content/40">
            选择一个候选作为匹配结果。匹配后会更新识别结果，随后可生成变更单。
          </p>
          <div v-if="!candidates.length" class="rounded-xl border border-dashed border-white/15 px-4 py-10 text-center text-xs text-base-content/40">
            当前条目没有候选。请先运行识别或重新刮削。
          </div>
          <div v-else class="flex flex-col gap-2.5">
            <CandidateCard
              v-for="candidate in candidates"
              :key="candidate.id"
              :candidate="candidate"
              :selected="candidate.selected"
              @choose="emit('choose', $event)"
            />
          </div>
        </div>
      </section>
    </div>
  </Teleport>
</template>
