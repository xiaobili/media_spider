<script setup lang="ts">
defineProps<{
  groupCount: number
  pendingCount: number
  appliedCount: number
}>()

const emit = defineEmits<{
  clear: []
  apply: []
  undo: []
}>()
</script>

<template>
  <div
    class="sticky bottom-3.5 z-[15] mt-3.5 flex flex-wrap items-center gap-3 rounded-xl border border-white/15 bg-[rgba(17,21,27,0.94)] px-3.5 py-2.5 shadow-[0_10px_30px_rgba(0,0,0,0.4)] backdrop-blur-[14px] max-sm:bottom-[70px]"
  >
    <div class="flex flex-wrap items-center gap-2.5 text-xs text-base-content/50">
      <strong class="text-base-content">{{ groupCount }} 个条目</strong>
      <span>· {{ pendingCount }} 个待应用操作</span>
      <span>· {{ appliedCount }} 个已应用操作</span>
    </div>
    <div class="flex-1"></div>
    <button class="btn btn-ghost btn-sm max-sm:hidden" type="button" @click="emit('clear')">
      清除选择
    </button>
    <button
      v-if="appliedCount"
      class="btn btn-error btn-outline btn-sm"
      type="button"
      @click="emit('undo')"
    >
      撤销选中操作
    </button>
    <button
      class="btn btn-primary btn-sm"
      type="button"
      :disabled="!pendingCount"
      @click="emit('apply')"
    >
      应用选中操作
    </button>
  </div>
</template>
