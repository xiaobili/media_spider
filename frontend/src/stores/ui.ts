import { shallowRef } from 'vue'
import { defineStore } from 'pinia'

export type ToastTone = 'info' | 'success' | 'warning' | 'danger'

export interface ToastMessage {
  id: number
  message: string
  tone: ToastTone
}

export type MenuKey = 'library' | 'user' | 'lib' | 'run'

export const useUiStore = defineStore('ui', () => {
  const toasts = shallowRef<ToastMessage[]>([])
  const searchOpen = shallowRef(false)
  const menu = shallowRef<MenuKey | null>(null)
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

  return {
    toasts,
    searchOpen,
    menu,
    pushToast,
    dismissToast,
    openSearch,
    closeSearch,
    setMenu,
    closeMenus,
  }
})
