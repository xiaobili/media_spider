<script setup lang="ts">
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
</script>

<template>
  <main class="mx-auto max-w-[1600px] px-4 py-8">
    <p class="eyebrow">媒体库</p>
    <h1 class="text-3xl font-bold">我的媒体库</h1>
    <p class="mt-2 text-sm text-base-content/60">
      首页正在实现中（{{ auth.user?.username ?? '未登录' }}）。
    </p>
  </main>
</template>
