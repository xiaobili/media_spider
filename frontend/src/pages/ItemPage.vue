<script setup lang="ts">
import { useRoute } from 'vue-router'

const route = useRoute()
</script>

<template>
  <main class="mx-auto max-w-[1600px] px-4 py-8">
    <p class="eyebrow">条目详情</p>
    <h1 class="text-3xl font-bold">条目 {{ route.params.itemId }}</h1>
    <p class="mt-2 text-sm text-base-content/60">详情页正在实现中。</p>
  </main>
</template>
