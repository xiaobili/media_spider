<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, useTemplateRef, watch } from 'vue'

import ConfirmDialog from '@/components/ConfirmDialog.vue'
import ProgressModal from '@/components/ProgressModal.vue'
import { useUiStore } from '@/stores/ui'

const ui = useUiStore()
const dialog = useTemplateRef<HTMLElement>('dialog')

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && ui.modal) ui.closeModal()
}

watch(
  () => ui.modal,
  async (value) => {
    if (!value) return
    await nextTick()
    dialog.value?.focus()
  },
)

onMounted(() => document.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => document.removeEventListener('keydown', onKeydown))
</script>

<template>
  <Teleport to="body">
    <div
      v-if="ui.modal"
      class="fixed inset-0 z-[80] flex items-center justify-center bg-[rgba(4,6,9,0.72)] p-5 backdrop-blur-[6px]"
      @click.self="ui.closeModal()"
    >
      <div ref="dialog" tabindex="-1" class="w-full outline-none">
        <div class="flex justify-center">
          <ConfirmDialog
            v-if="ui.modal.kind === 'confirm'"
            :title="ui.modal.title"
            :text="ui.modal.text"
            :confirm-label="ui.modal.confirmLabel"
            :danger="ui.modal.danger"
            @confirm="ui.confirmModal()"
            @cancel="ui.closeModal()"
          />
          <ProgressModal
            v-else
            :title="ui.modal.title"
            :steps="ui.modal.steps"
            :progress="ui.modal.progress"
            :text="ui.modal.text"
            :indeterminate="ui.modal.indeterminate"
          />
        </div>
      </div>
    </div>
  </Teleport>
</template>
