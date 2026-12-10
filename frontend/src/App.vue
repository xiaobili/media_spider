<script setup lang="ts">
import { computed } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'
import { RouterView, useRoute, useRouter } from 'vue-router'

import type { LibraryDTO } from '@/api/types'
import LibraryWizard from '@/components/LibraryWizard.vue'
import ModalHost from '@/components/ModalHost.vue'
import ToastHost from '@/components/ToastHost.vue'
import AppShell from '@/layouts/AppShell.vue'
import { useAuthStore } from '@/stores/auth'
import { useUiStore } from '@/stores/ui'

const route = useRoute()
const router = useRouter()
const queryClient = useQueryClient()
const ui = useUiStore()
const auth = useAuthStore()
const isPublic = computed(() => route.meta.public === true)
const showShell = computed(
  () => !isPublic.value && auth.ready && auth.isAuthenticated,
)

function onLibrarySaved(library: LibraryDTO): void {
  void queryClient.invalidateQueries({ queryKey: ['libraries'] })
  ui.closeLibraryWizard()
  void router.push({ name: 'library', params: { libraryId: library.id } })
}
</script>

<template>
  <AppShell v-if="showShell">
    <RouterView />
  </AppShell>
  <RouterView v-else-if="isPublic" />
  <div v-else class="flex min-h-screen items-center justify-center text-sm text-base-content/40">
    <span class="loading loading-spinner loading-sm"></span>
  </div>
  <LibraryWizard
    v-if="showShell"
    :open="ui.libraryWizardOpen"
    :library="ui.editingLibrary"
    @close="ui.closeLibraryWizard()"
    @saved="onLibrarySaved"
  />
  <ToastHost />
  <ModalHost />
</template>
