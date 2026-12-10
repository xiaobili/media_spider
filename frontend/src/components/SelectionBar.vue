<script setup lang="ts">
import Icon from '@/components/Icon.vue'

defineProps<{ count: number }>()

const emit = defineEmits<{
  clear: []
  plan: []
  scan: []
  ignore: []
}>()
</script>

<template>
  <div
    class="sticky bottom-3.5 z-[15] mt-3.5 flex flex-wrap items-center gap-3 rounded-xl border border-white/15 bg-[rgba(17,21,27,0.94)] px-3.5 py-2.5 shadow-[0_10px_30px_rgba(0,0,0,0.4)] backdrop-blur-[14px] max-sm:bottom-[70px]"
  >
    <div class="flex flex-wrap items-center gap-2.5 text-xs text-base-content/60">
      <strong class="text-base-content">已选 {{ count }} 部</strong>
      <span>· 可单独或批量识别 / 生成变更单</span>
    </div>
    <div class="flex-1"></div>
    <button class="btn btn-ghost btn-sm max-sm:hidden" type="button" @click="emit('clear')">
      清除选择
    </button>
    <button class="btn btn-outline btn-sm" type="button" @click="emit('scan')">
      <Icon name="refresh" :size="14" /> 识别所选
    </button>
    <button class="btn btn-primary btn-sm" type="button" @click="emit('plan')">
      <Icon name="arrowDown" :size="14" /> 生成变更单
    </button>
    <button class="btn btn-outline btn-sm" type="button" @click="emit('ignore')">
      忽略所选
    </button>
  </div>
</template>
