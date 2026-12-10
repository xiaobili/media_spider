<script setup lang="ts">
import { computed } from 'vue'

import { useHealthQuery } from '@/api/queries'
import Icon from '@/components/Icon.vue'
import { useUiStore } from '@/stores/ui'

const ui = useUiStore()
const healthQuery = useHealthQuery()
const health = computed(() => healthQuery.data.value ?? null)

async function copyDiagnostics(): Promise<void> {
  const text = health.value
    ? `MediaSpider ${health.value.version} · db=${health.value.db} · migrations=${health.value.migrations} · worker=${health.value.worker}`
    : 'MediaSpider · health unavailable'
  try {
    await navigator.clipboard.writeText(text)
    ui.pushToast('已复制诊断信息', 'success')
  } catch {
    ui.pushToast('无法访问剪贴板，请手动选择文本。', 'warning')
  }
}
</script>

<template>
  <section class="rounded-xl border border-white/8 bg-base-200 p-5">
    <div class="mb-4 flex items-center justify-between gap-3">
      <h2 class="text-lg font-semibold">关于</h2>
      <span
        class="badge badge-sm border"
        :class="health?.status === 'ok' ? 'tone-green' : 'tone-amber'"
      >
        <Icon :name="health?.status === 'ok' ? 'check' : 'alert'" :size="10" />
        {{ health?.status === 'ok' ? '运行正常' : health ? '状态异常' : '读取中…' }}
      </span>
    </div>
    <dl class="grid grid-cols-[100px_1fr] gap-x-3 gap-y-2 text-xs">
      <dt class="text-base-content/40">版本</dt><dd class="mono">{{ health?.version ?? '—' }}</dd>
      <dt class="text-base-content/40">数据库</dt><dd>SQLite · WAL · {{ health?.db ?? '—' }}</dd>
      <dt class="text-base-content/40">迁移</dt><dd>{{ health?.migrations ?? '—' }}</dd>
      <dt class="text-base-content/40">Worker</dt><dd>{{ health?.worker ?? '—' }}</dd>
      <dt class="text-base-content/40">前端</dt><dd>Vue 3 + TypeScript · Tailwind + DaisyUI</dd>
      <dt class="text-base-content/40">运行模式</dt><dd>单进程 asyncio · 单用户</dd>
    </dl>
    <div class="mt-4">
      <button class="btn btn-outline btn-sm" type="button" @click="copyDiagnostics">
        <Icon name="copy" :size="14" /> 复制诊断信息
      </button>
    </div>
  </section>
</template>
