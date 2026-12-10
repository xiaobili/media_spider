<script setup lang="ts">
defineProps<{ title: string; text: string }>()
</script>

<template>
  <div
    class="flex w-full flex-col items-center justify-center gap-2 rounded-2xl border border-dashed border-white/15 bg-white/[0.015] px-5 py-14 text-center"
  >
    <div
      class="mb-1 flex h-13 w-13 items-center justify-center rounded-[14px] border border-primary/20 bg-primary/10 text-primary"
    >
      <slot name="icon" />
    </div>
    <h3 class="text-base font-semibold">{{ title }}</h3>
    <p class="max-w-[420px] text-xs text-base-content/50">{{ text }}</p>
    <slot />
  </div>
</template>
