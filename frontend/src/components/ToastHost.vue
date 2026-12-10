<script setup lang="ts">
import { useUiStore } from '@/stores/ui'

const ui = useUiStore()
</script>

<template>
  <Teleport to="body">
    <div
      class="pointer-events-none fixed bottom-5 right-5 z-[90] flex w-[min(360px,calc(100vw-32px))] flex-col gap-2"
      role="status"
      aria-live="polite"
    >
      <div
        v-for="toast in ui.toasts"
        :key="toast.id"
        class="pointer-events-auto flex items-start gap-2.5 rounded-[10px] border border-white/10 border-l-[3px] bg-[rgba(23,28,36,0.96)] px-3 py-2.5 text-xs text-base-content shadow-[0_14px_36px_rgba(0,0,0,0.45)]"
        :class="{
          'border-l-success': toast.tone === 'success',
          'border-l-warning': toast.tone === 'warning',
          'border-l-error': toast.tone === 'danger',
          'border-l-primary': toast.tone === 'info',
        }"
      >
        <span
          class="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full"
          :class="{
            'bg-success': toast.tone === 'success',
            'bg-warning': toast.tone === 'warning',
            'bg-error': toast.tone === 'danger',
            'bg-primary': toast.tone === 'info',
          }"
        ></span>
        <span>{{ toast.message }}</span>
      </div>
    </div>
  </Teleport>
</template>
