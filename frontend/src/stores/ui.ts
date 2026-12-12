import { shallowRef } from 'vue'
import { defineStore } from 'pinia'

import type { LibraryDTO } from '@/api/types'

export type ToastTone = 'info' | 'success' | 'warning' | 'danger'

export interface ToastMessage {
  id: number
  message: string
  tone: ToastTone
}

export type MenuKey = 'library' | 'user' | 'lib' | 'run'

export interface ConfirmModalState {
  kind: 'confirm'
  title: string
  text: string
  confirmLabel: string
  danger: boolean
  onConfirm: () => void
}

export interface ProgressModalState {
  kind: 'progress'
  title: string
  steps: string[]
  progress: number
  text: string
  indeterminate: boolean
}

export type ModalState = ConfirmModalState | ProgressModalState

export const useUiStore = defineStore('ui', () => {
  const toasts = shallowRef<ToastMessage[]>([])
  const searchOpen = shallowRef(false)
  const menu = shallowRef<MenuKey | null>(null)
  const modal = shallowRef<ModalState | null>(null)
  const libraryWizardOpen = shallowRef(false)
  const editingLibrary = shallowRef<LibraryDTO | null>(null)
  let sequence = 0

  function dismissToast(id: number): void {
    toasts.value = toasts.value.filter((toast) => toast.id !== id)
  }

  function pushToast(message: string, tone: ToastTone = 'info'): void {
    const id = ++sequence
    toasts.value = [...toasts.value, { id, message, tone }]
    window.setTimeout(() => dismissToast(id), 3200)
  }

  function openSearch(): void {
    menu.value = null
    searchOpen.value = true
  }

  function closeSearch(): void {
    searchOpen.value = false
  }

  function setMenu(value: MenuKey | null): void {
    menu.value = menu.value === value ? null : value
    searchOpen.value = false
  }

  function closeMenus(): void {
    menu.value = null
  }

  function openConfirm(options: {
    title: string
    text: string
    confirmLabel?: string
    danger?: boolean
    onConfirm: () => void
  }): void {
    menu.value = null
    modal.value = {
      kind: 'confirm',
      title: options.title,
      text: options.text,
      confirmLabel: options.confirmLabel ?? '确认',
      danger: options.danger ?? false,
      onConfirm: options.onConfirm,
    }
  }

  function openProgress(
    title: string,
    steps: string[],
    options: { indeterminate?: boolean } = {},
  ): void {
    menu.value = null
    modal.value = {
      kind: 'progress',
      title,
      steps,
      progress: 0,
      text: steps[0] ?? '',
      indeterminate: options.indeterminate ?? false,
    }
  }

  function setProgress(progress: number, text?: string): void {
    if (modal.value?.kind !== 'progress') return
    modal.value = {
      ...modal.value,
      progress: Math.max(0, Math.min(100, progress)),
      text: text ?? modal.value.text,
    }
  }

  function confirmModal(): void {
    const current = modal.value
    modal.value = null
    if (current?.kind === 'confirm') current.onConfirm()
  }

  function closeModal(): void {
    modal.value = null
  }

  function openLibraryWizard(library: LibraryDTO | null = null): void {
    menu.value = null
    editingLibrary.value = library
    libraryWizardOpen.value = true
  }

  function closeLibraryWizard(): void {
    libraryWizardOpen.value = false
    editingLibrary.value = null
  }

  return {
    toasts,
    searchOpen,
    menu,
    modal,
    libraryWizardOpen,
    editingLibrary,
    pushToast,
    dismissToast,
    openSearch,
    closeSearch,
    setMenu,
    closeMenus,
    openConfirm,
    openProgress,
    setProgress,
    confirmModal,
    closeModal,
    openLibraryWizard,
    closeLibraryWizard,
  }
})
