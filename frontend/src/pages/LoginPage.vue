<script setup lang="ts">
import { computed, shallowRef } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { ApiError } from '@/api/client'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const setupMode = shallowRef(auth.needsSetup)
const username = shallowRef('admin')
const password = shallowRef('')
const confirmation = shallowRef('')
const error = shallowRef<string | null>(null)
const pending = shallowRef(false)

const title = computed(() => (setupMode.value ? '初始化管理员' : '登录'))
const submitLabel = computed(() => (setupMode.value ? '创建管理员' : '登录'))

function toggleMode(): void {
  setupMode.value = !setupMode.value
  password.value = ''
  confirmation.value = ''
  error.value = null
}

async function submit(): Promise<void> {
  error.value = null
  if (!username.value.trim()) {
    error.value = '请填写用户名。'
    return
  }
  if (!password.value) {
    error.value = '请填写密码。'
    return
  }
  if (setupMode.value && password.value.length < 8) {
    error.value = '密码至少 8 位。'
    return
  }
  if (setupMode.value && password.value !== confirmation.value) {
    error.value = '两次输入的密码不一致。'
    return
  }
  pending.value = true
  try {
    if (setupMode.value) {
      await auth.setup(username.value.trim(), password.value)
    } else {
      await auth.login(username.value.trim(), password.value)
    }
    const redirect =
      typeof route.query.redirect === 'string' ? route.query.redirect : '/'
    await router.push(redirect)
  } catch (cause) {
    error.value =
      cause instanceof ApiError
        ? cause.message
        : cause instanceof Error
          ? cause.message
          : '请求失败，请稍后重试。'
  } finally {
    pending.value = false
  }
}
</script>

<template>
  <main class="flex min-h-screen items-center justify-center px-4 py-8">
    <section
      class="w-full max-w-[420px] rounded-[20px] border border-white/10 bg-base-200 p-7 shadow-[0_18px_50px_rgba(0,0,0,0.55)]"
    >
      <div class="mb-5 flex items-center justify-center gap-2.5">
        <span class="brand-mark" aria-hidden="true"></span>
        <span class="text-lg font-bold tracking-tight">MediaSpider</span>
      </div>

      <h1 class="text-center text-2xl font-bold">{{ title }}</h1>
      <p class="mt-1 text-center text-xs text-base-content/50">
        单用户 · 内网部署 · 媒体库整理
      </p>

      <form class="mt-5 flex flex-col gap-3" @submit.prevent="submit">
        <label class="flex flex-col gap-1.5">
          <span class="text-xs font-semibold text-base-content/70">用户名</span>
          <input
            v-model="username"
            class="input input-bordered w-full"
            autocomplete="username"
            :disabled="pending"
          />
        </label>

        <label class="flex flex-col gap-1.5">
          <span class="text-xs font-semibold text-base-content/70">密码</span>
          <input
            v-model="password"
            class="input input-bordered w-full"
            type="password"
            :autocomplete="setupMode ? 'new-password' : 'current-password'"
            :placeholder="setupMode ? '至少 8 位' : ''"
            :disabled="pending"
          />
        </label>

        <label v-if="setupMode" class="flex flex-col gap-1.5">
          <span class="text-xs font-semibold text-base-content/70">确认密码</span>
          <input
            v-model="confirmation"
            class="input input-bordered w-full"
            type="password"
            autocomplete="new-password"
            :disabled="pending"
          />
        </label>

        <p
          v-if="error"
          class="rounded-lg border border-error/30 bg-error/10 px-3 py-2 text-xs text-error"
          role="alert"
        >
          {{ error }}
        </p>

        <button class="btn btn-primary mt-1 w-full" type="submit" :disabled="pending">
          <span v-if="pending" class="loading loading-spinner loading-xs"></span>
          {{ submitLabel }}
        </button>
      </form>

      <p class="mt-4 text-center text-[11px] text-base-content/40">
        {{ setupMode ? '已有管理员？' : '首次使用？' }}
        <button class="link link-primary" type="button" @click="toggleMode">
          {{ setupMode ? '去登录' : '初始化管理员' }}
        </button>
      </p>
    </section>
  </main>
</template>

<style scoped>
.brand-mark {
  position: relative;
  width: 28px;
  height: 28px;
  border-radius: 8px;
  background: linear-gradient(135deg, #00a4dc, #7bd0ee 60%, #5b9dff);
  box-shadow: 0 0 22px rgba(0, 164, 220, 0.35);
  transform: rotate(-8deg);
}

.brand-mark::after {
  content: '';
  position: absolute;
  inset: 7px;
  border-radius: 3px;
  background: #0a0c10;
  transform: rotate(18deg);
}
</style>
