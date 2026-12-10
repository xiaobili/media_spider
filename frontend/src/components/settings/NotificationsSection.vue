<script setup lang="ts">
import { reactive, shallowRef, watch } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'

import { apiRequest } from '@/api/client'
import { useSettingsQuery } from '@/api/queries'
import { useUiStore } from '@/stores/ui'

const ui = useUiStore()
const queryClient = useQueryClient()
const settingsQuery = useSettingsQuery()
const pending = shallowRef(false)
const form = reactive({ webhookUrl: '', enabled: true })

watch(
  () => settingsQuery.data.value?.notifications,
  (value) => {
    if (!value) return
    form.webhookUrl = value.webhook_url ?? ''
    form.enabled = value.enabled
  },
  { immediate: true },
)

async function save(): Promise<void> {
  pending.value = true
  try {
    await apiRequest('/api/settings/notifications', {
      method: 'PUT',
      body: { webhook_url: form.webhookUrl.trim() || null, enabled: form.enabled },
    })
    await queryClient.invalidateQueries({ queryKey: ['settings'] })
    ui.pushToast('通知设置已保存', 'success')
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '保存通知设置失败', 'danger')
  } finally {
    pending.value = false
  }
}

async function test(): Promise<void> {
  try {
    const result = await apiRequest<{ ok: boolean; message?: string | null }>(
      '/api/settings/notifications/test',
      { method: 'POST' },
    )
    ui.pushToast(
      result.ok ? (result.message ?? '测试通知已发送') : (result.message ?? '发送测试通知失败'),
      result.ok ? 'success' : 'danger',
    )
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '发送测试通知失败', 'danger')
  }
}
</script>

<template>
  <section class="rounded-xl border border-white/8 bg-base-200 p-5">
    <div class="mb-4 flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 class="text-lg font-semibold">通知</h2>
        <p class="text-xs text-base-content/40">运行失败或自动应用失败时发送 webhook。</p>
      </div>
      <button class="btn btn-primary btn-sm" type="button" :disabled="pending" @click="save">
        <span v-if="pending" class="loading loading-spinner loading-xs"></span> 保存
      </button>
    </div>

    <div class="grid gap-3">
      <label class="field">
        <span>Webhook URL</span>
        <input
          v-model="form.webhookUrl"
          class="input input-bordered"
          placeholder="https://…"
        />
      </label>
      <label class="flex items-center gap-2.5 text-xs text-base-content/60">
        <input v-model="form.enabled" class="toggle toggle-primary toggle-sm" type="checkbox" />
        启用通知
      </label>
    </div>

    <div class="mt-4 flex flex-wrap items-center gap-2">
      <button class="btn btn-outline btn-sm" type="button" @click="test">发送测试通知</button>
      <span class="hint">webhook 超时或失败不会改变运行状态。</span>
    </div>
  </section>
</template>

<style scoped>
.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.field > span:first-child {
  font-size: 11.5px;
  font-weight: 600;
  color: rgba(242, 245, 249, 0.7);
}

.hint {
  font-size: 10.5px;
  color: rgba(242, 245, 249, 0.4);
}
</style>
