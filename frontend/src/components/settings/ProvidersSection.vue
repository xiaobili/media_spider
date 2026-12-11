<script setup lang="ts">
import { computed, reactive, shallowRef, watch } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'

import { apiRequest } from '@/api/client'
import { useSettingsQuery } from '@/api/queries'
import Icon from '@/components/Icon.vue'
import {
  providerUpdatePayload,
  type ProviderForm,
} from '@/lib/settings'
import { useUiStore } from '@/stores/ui'

const ui = useUiStore()
const queryClient = useQueryClient()
const settingsQuery = useSettingsQuery()
const providers = computed(() => settingsQuery.data.value?.providers ?? [])
const forms = reactive<Record<string, ProviderForm>>({})
const pending = shallowRef<string | null>(null)

watch(
  providers,
  (list) => {
    for (const provider of list) {
      const form = forms[provider.provider]
      if (!form) {
        forms[provider.provider] = {
          enabled: provider.enabled,
          priority: String(provider.priority),
          secret: '',
        }
      } else {
        form.enabled = provider.enabled
        form.priority = String(provider.priority)
      }
    }
  },
  { immediate: true },
)

async function save(provider: 'tmdb' | 'bangumi'): Promise<void> {
  const form = forms[provider]
  if (!form) return
  pending.value = provider
  try {
    await apiRequest('/api/settings/providers', {
      method: 'PUT',
      body: providerUpdatePayload(provider, form),
    })
    form.secret = ''
    await queryClient.invalidateQueries({ queryKey: ['settings'] })
    ui.pushToast(`${provider === 'tmdb' ? 'TMDB' : 'Bangumi'} 设置已保存`, 'success')
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '保存失败', 'danger')
  } finally {
    pending.value = null
  }
}
</script>

<template>
  <section class="rounded-xl border border-white/8 bg-base-200 p-5">
    <div class="mb-4">
      <h2 class="text-lg font-semibold">Provider</h2>
      <p class="text-xs text-base-content/40">
        电影 / 电视剧优先 TMDB；动漫优先 Bangumi。优先级数字越小越先使用。
      </p>
    </div>

    <div
      v-for="provider in providers"
      :key="provider.provider"
      class="flex flex-wrap items-center justify-between gap-3 border-b border-white/8 py-3 last:border-b-0"
    >
      <div class="min-w-0">
        <div class="text-xs font-semibold">{{ provider.provider === 'tmdb' ? 'TMDB' : 'Bangumi' }}</div>
        <div class="text-[10.5px] text-base-content/40">
          {{ provider.provider === 'tmdb' ? '电影与电视剧主数据源' : '动漫中文标题与集数' }}
        </div>
      </div>
      <div class="flex flex-wrap items-center gap-2.5">
        <span class="rounded-lg border border-white/8 bg-base-300 px-2.5 py-1.5 font-mono text-[11px] text-base-content/40">
          {{ provider.credentials_configured ? `已配置 ${provider.credentials_masked ?? ''}` : '未配置' }}
        </span>
        <input
          v-model="forms[provider.provider].secret"
          class="input input-bordered input-sm w-[180px]"
          type="password"
          placeholder="留空保持不变"
          :aria-label="`${provider.provider} 密钥`"
        />
        <label class="flex items-center gap-1.5 whitespace-nowrap">
          <span class="text-[10px] text-base-content/40">优先级</span>
          <input
            v-model="forms[provider.provider].priority"
            class="input input-bordered input-sm w-[70px]"
            inputmode="numeric"
          />
        </label>
        <input
          v-model="forms[provider.provider].enabled"
          class="toggle toggle-primary toggle-sm"
          type="checkbox"
          :aria-label="`启用 ${provider.provider}`"
        />
        <button
          class="btn btn-primary btn-sm"
          type="button"
          :disabled="pending === provider.provider"
          @click="save(provider.provider as 'tmdb' | 'bangumi')"
        >
          <span v-if="pending === provider.provider" class="loading loading-spinner loading-xs"></span>
          保存
        </button>
      </div>
    </div>

    <div class="mt-4 rounded-lg border border-white/8 bg-base-300 px-3 py-2.5 text-[11px] text-base-content/50">
      搜索语言固定为 <span class="mono text-base-content/70">zh-CN</span>，缺失字段回退
      <span class="mono text-base-content/70">en-US</span>。
    </div>
    <p class="mt-2 flex items-center gap-1.5 text-[10.5px] text-base-content/40">
      <Icon name="alert" :size="12" /> 密钥保存后只显示掩码；留空保存表示保留现有密钥。
    </p>
  </section>
</template>
