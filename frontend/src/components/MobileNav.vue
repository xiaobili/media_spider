<script setup lang="ts">
import { useRoute, useRouter } from 'vue-router'

import Icon from '@/components/Icon.vue'
import { useUiStore } from '@/stores/ui'

const route = useRoute()
const router = useRouter()
const ui = useUiStore()
</script>

<template>
  <nav
    class="fixed inset-x-0 bottom-0 z-40 border-t border-white/8 bg-[rgba(10,12,16,0.94)] pb-[env(safe-area-inset-bottom,0px)] backdrop-blur-[18px] sm:hidden"
    aria-label="移动端导航"
  >
    <div class="flex h-[62px] px-2.5">
      <button
        class="flex flex-1 flex-col items-center justify-center gap-0.5 text-[10px] font-semibold"
        :class="route.name === 'home' ? 'text-primary' : 'text-base-content/40'"
        type="button"
        @click="router.push({ name: 'home' })"
      >
        <Icon name="home" :size="20" /><span>首页</span>
      </button>
      <button
        class="flex flex-1 flex-col items-center justify-center gap-0.5 text-[10px] font-semibold text-base-content/40"
        type="button"
        @click="ui.openSearch()"
      >
        <Icon name="search" :size="20" /><span>搜索</span>
      </button>
      <button
        class="flex flex-1 flex-col items-center justify-center gap-0.5 text-[10px] font-semibold"
        :class="route.name === 'activity' ? 'text-primary' : 'text-base-content/40'"
        type="button"
        @click="router.push({ name: 'activity' })"
      >
        <Icon name="activity" :size="20" /><span>活动</span>
      </button>
      <button
        class="flex flex-1 flex-col items-center justify-center gap-0.5 text-[10px] font-semibold"
        :class="route.name === 'settings' ? 'text-primary' : 'text-base-content/40'"
        type="button"
        @click="router.push({ name: 'settings' })"
      >
        <Icon name="settings" :size="20" /><span>设置</span>
      </button>
    </div>
  </nav>
</template>
