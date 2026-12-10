import { computed, shallowRef } from 'vue'
import { defineStore } from 'pinia'

import { ApiError, apiRequest, setCsrfToken } from '@/api/client'
import type { AuthSessionDTO, HealthDTO, MeDTO, UserDTO } from '@/api/types'

export const useAuthStore = defineStore('auth', () => {
  const user = shallowRef<UserDTO | null>(null)
  const csrfToken = shallowRef<string | null>(null)
  const expiresAt = shallowRef<string | null>(null)
  const needsSetup = shallowRef(false)
  const ready = shallowRef(false)
  const bootstrapError = shallowRef<string | null>(null)

  const isAuthenticated = computed(() => user.value !== null)
  let bootstrapPromise: Promise<void> | null = null

  function applySession(session: AuthSessionDTO): void {
    user.value = session.user
    csrfToken.value = session.csrf_token
    expiresAt.value = session.expires_at
    setCsrfToken(session.csrf_token)
  }

  function clearSession(): void {
    user.value = null
    csrfToken.value = null
    expiresAt.value = null
    setCsrfToken(null)
  }

  async function bootstrap(force = false): Promise<void> {
    if (ready.value && !force) return
    if (!force && bootstrapPromise) return bootstrapPromise
    bootstrapPromise = (async () => {
      bootstrapError.value = null
      try {
        const health = await apiRequest<HealthDTO>('/api/health')
        needsSetup.value = health.needs_setup
      } catch {
        needsSetup.value = false
      }
      try {
        const me = await apiRequest<MeDTO>('/api/auth/me')
        applySession({
          user: me.user,
          csrf_token: me.csrf_token,
          expires_at: me.expires_at,
        })
        needsSetup.value = me.needs_setup
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) {
          clearSession()
        } else {
          bootstrapError.value =
            error instanceof Error ? error.message : '无法连接服务器'
        }
      } finally {
        ready.value = true
        bootstrapPromise = null
      }
    })()
    return bootstrapPromise
  }

  async function login(username: string, password: string): Promise<void> {
    const session = await apiRequest<AuthSessionDTO>('/api/auth/login', {
      method: 'POST',
      body: { username, password },
    })
    applySession(session)
    needsSetup.value = false
  }

  async function setup(username: string, password: string): Promise<void> {
    const session = await apiRequest<AuthSessionDTO>('/api/auth/setup', {
      method: 'POST',
      body: { username, password },
    })
    applySession(session)
    needsSetup.value = false
  }

  async function logout(): Promise<void> {
    try {
      await apiRequest<void>('/api/auth/logout', { method: 'POST' })
    } finally {
      clearSession()
    }
  }

  return {
    user,
    csrfToken,
    expiresAt,
    needsSetup,
    ready,
    bootstrapError,
    isAuthenticated,
    bootstrap,
    login,
    setup,
    logout,
    clearSession,
  }
})
