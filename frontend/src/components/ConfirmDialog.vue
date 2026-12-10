<script setup lang="ts">
defineProps<{
  title: string
  text: string
  confirmLabel: string
  danger: boolean
}>()

const emit = defineEmits<{ confirm: []; cancel: [] }>()
</script>

<template>
  <section
    class="w-[min(560px,100%)] rounded-[18px] border border-white/15 bg-base-200 shadow-[0_18px_50px_rgba(0,0,0,0.55)]"
    role="dialog"
    aria-modal="true"
    aria-labelledby="modal-title"
  >
    <header class="flex items-center justify-between gap-3 px-5 pb-3 pt-4">
      <h2 id="modal-title" class="text-lg font-semibold">{{ title }}</h2>
      <button class="btn btn-ghost btn-sm btn-square" aria-label="关闭" @click="emit('cancel')">
        ×
      </button>
    </header>
    <div class="px-5 pb-4 text-sm leading-7 text-base-content/70">{{ text }}</div>
    <footer class="flex flex-wrap justify-end gap-2 border-t border-white/10 px-5 py-3">
      <button class="btn btn-ghost" type="button" @click="emit('cancel')">取消</button>
      <button
        class="btn"
        :class="danger ? 'btn-error' : 'btn-primary'"
        type="button"
        @click="emit('confirm')"
      >
        {{ confirmLabel }}
      </button>
    </footer>
  </section>
</template>
