<script setup lang="ts">
import { computed } from 'vue'

import { statusLabel, statusTone } from '@/lib/format'

const props = defineProps<{ status: string; extra?: string }>()

const toneClass = computed(() => `tone-${statusTone(props.status)}`)
</script>

<template>
  <span class="badge badge-sm border font-bold" :class="[toneClass, extra]">
    {{ statusLabel(status) }}
  </span>
</template>
