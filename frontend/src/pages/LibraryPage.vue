<script setup lang="ts">
import { useRoute } from 'vue-router'

const route = useRoute()
</script>

<template>
  <main class="mx-auto max-w-[1600px] px-4 py-8">
    <p class="eyebrow">媒体库</p>
    <h1 class="text-3xl font-bold">媒体库 {{ route.params.libraryId }}</h1>
    <p class="mt-2 text-sm text-base-content/60">浏览页正在实现中。</p>
  </main>
</template>
