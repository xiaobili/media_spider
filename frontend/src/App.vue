<script setup lang="ts">
import { computed } from 'vue'
import { RouterView, useRoute } from 'vue-router'

import ModalHost from '@/components/ModalHost.vue'
import ToastHost from '@/components/ToastHost.vue'
import AppShell from '@/layouts/AppShell.vue'

const route = useRoute()
const isPublic = computed(() => route.meta.public === true)
</script>

<template>
  <AppShell v-if="!isPublic">
    <RouterView />
  </AppShell>
  <RouterView v-else />
  <ToastHost />
  <ModalHost />
</template>
