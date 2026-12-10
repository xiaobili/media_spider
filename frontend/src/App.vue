<script setup lang="ts">
import { computed } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'
import { RouterView, useRoute, useRouter } from 'vue-router'

import type { LibraryDTO } from '@/api/types'
import LibraryWizard from '@/components/LibraryWizard.vue'
import ModalHost from '@/components/ModalHost.vue'
import ToastHost from '@/components/ToastHost.vue'
import AppShell from '@/layouts/AppShell.vue'
import { useUiStore } from '@/stores/ui'

const route = useRoute()
const router = useRouter()
const queryClient = useQueryClient()
const ui = useUiStore()
const isPublic = computed(() => route.meta.public === true)

function onLibrarySaved(library: LibraryDTO): void {
  void queryClient.invalidateQueries({ queryKey: ['libraries'] })
  ui.closeLibraryWizard()
  void router.push({ name: 'library', params: { libraryId: library.id } })
}
</script>

<template>
  <AppShell v-if="!isPublic">
    <RouterView />
  </AppShell>
  <RouterView v-else />
  <LibraryWizard
    v-if="!isPublic"
    :open="ui.libraryWizardOpen"
    :library="ui.editingLibrary"
    @close="ui.closeLibraryWizard()"
    @saved="onLibrarySaved"
  />
  <ToastHost />
  <ModalHost />
</template>
