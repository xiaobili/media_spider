<script setup lang="ts">
import { onBeforeUnmount, onMounted } from 'vue'

import MobileNav from '@/components/MobileNav.vue'
import SearchOverlay from '@/components/SearchOverlay.vue'
import TopBar from '@/components/TopBar.vue'
import { useUiStore } from '@/stores/ui'

const ui = useUiStore()

function onKeydown(event: KeyboardEvent): void {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    ui.openSearch()
  }
}

onMounted(() => document.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => document.removeEventListener('keydown', onKeydown))
</script>

<template>
  <a class="skip-link" href="#main">跳到主要内容</a>
  <TopBar />
  <main id="main" tabindex="-1">
    <slot />
  </main>
  <MobileNav />
  <SearchOverlay />
</template>
