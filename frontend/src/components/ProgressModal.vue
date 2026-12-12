<script setup lang="ts">
defineProps<{
  title: string
  steps: string[]
  progress: number
  text: string
  indeterminate?: boolean
}>()
</script>

<template>
  <section
    class="w-[min(560px,100%)] rounded-[18px] border border-white/15 bg-base-200 p-6 shadow-[0_18px_50px_rgba(0,0,0,0.55)]"
    role="dialog"
    aria-modal="true"
    aria-labelledby="progress-title"
  >
    <h2 id="progress-title" class="text-center text-lg font-semibold">{{ title }}</h2>
    <div class="mt-4 flex flex-col items-center gap-3 text-center">
      <span class="loading loading-spinner loading-lg text-primary"></span>
      <p class="text-sm text-base-content/80">{{ text }}</p>
      <progress
        v-if="!indeterminate"
        class="progress progress-primary w-full"
        :value="progress"
        max="100"
      ></progress>
      <p class="text-xs text-base-content/40">
        <template v-if="!indeterminate">{{ Math.round(progress) }}% · </template>{{ steps.join(' · ') }}
      </p>
    </div>
  </section>
</template>
