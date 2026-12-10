import { createRouter, createWebHistory } from 'vue-router'

import { setCsrfRefresher, setUnauthorizedHandler } from '@/api/client'
import { useAuthStore } from '@/stores/auth'

declare module 'vue-router' {
  interface RouteMeta {
    public?: boolean
  }
}

const router = createRouter({
  history: createWebHistory(),
  scrollBehavior: () => ({ top: 0 }),
  routes: [
    {
      path: '/login',
      name: 'login',
      component: () => import('@/pages/LoginPage.vue'),
      meta: { public: true },
    },
    {
      path: '/',
      name: 'home',
      component: () => import('@/pages/HomePage.vue'),
    },
    {
      path: '/libraries/:libraryId',
      name: 'library',
      component: () => import('@/pages/LibraryPage.vue'),
    },
    {
      path: '/libraries/:libraryId/review/:changesetId?',
      name: 'review',
      component: () => import('@/pages/ReviewPage.vue'),
    },
    {
      path: '/items/:itemId',
      name: 'item',
      component: () => import('@/pages/ItemPage.vue'),
    },
    {
      path: '/activity',
      name: 'activity',
      component: () => import('@/pages/ActivityPage.vue'),
    },
    {
      path: '/settings/:section?',
      name: 'settings',
      component: () => import('@/pages/SettingsPage.vue'),
    },
    {
      path: '/:pathMatch(.*)*',
      redirect: '/',
    },
  ],
})

router.beforeEach(async (to) => {
  const auth = useAuthStore()
  await auth.bootstrap()
  if (to.meta.public) {
    if (to.name === 'login' && auth.isAuthenticated) {
      return { name: 'home' }
    }
    return true
  }
  if (!auth.isAuthenticated) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  return true
})

export function installAuthHandlers(): void {
  setUnauthorizedHandler(() => {
    const auth = useAuthStore()
    auth.clearSession()
    if (router.currentRoute.value.name !== 'login') {
      void router.push({ name: 'login' })
    }
  })
  setCsrfRefresher(async () => {
    const auth = useAuthStore()
    await auth.bootstrap(true)
    return Boolean(auth.csrfToken)
  })
}

export default router
