<script setup lang="ts">
import { useRoute } from 'vue-router'

const route = useRoute()
</script>

<template>
  <main class="mx-auto max-w-[1600px] px-4 py-8">
    <p class="eyebrow">设置</p>
    <h1 class="text-3xl font-bold">设置</h1>
    <p class="mt-2 text-sm text-base-content/60">
      分区 {{ route.params.section ?? 'endpoints' }} 正在实现中。
    </p>
  </main>
</template>
