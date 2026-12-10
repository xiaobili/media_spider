<script setup lang="ts">
import { useRoute } from 'vue-router'

const route = useRoute()
</script>

<template>
  <main class="mx-auto max-w-[1600px] px-4 py-8">
    <p class="eyebrow">变更单审核</p>
    <h1 class="text-3xl font-bold">审核工作台</h1>
    <p class="mt-2 text-sm text-base-content/60">
      变更单 {{ route.params.changesetId ?? '（由库页生成）' }} 正在实现中。
    </p>
  </main>
</template>
