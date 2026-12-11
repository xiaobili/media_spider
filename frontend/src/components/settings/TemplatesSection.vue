<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'

import { apiRequest } from '@/api/client'
import { useSettingsQuery } from '@/api/queries'
import type { NamingTemplateDTO } from '@/api/types'
import Icon from '@/components/Icon.vue'
import { previewTemplate } from '@/lib/settings'
import { useUiStore } from '@/stores/ui'

const ui = useUiStore()
const queryClient = useQueryClient()
const settingsQuery = useSettingsQuery()
const rows = ref<NamingTemplateDTO[]>([])
const selectedId = shallowRef<string | null>(null)

watch(
  () => settingsQuery.data.value?.templates,
  (templates) => {
    if (!templates) return
    rows.value = templates.map((template) => ({ ...template }))
    if (!selectedId.value || !rows.value.some((row) => row.id === selectedId.value)) {
      selectedId.value = rows.value[0]?.id ?? null
    }
  },
  { immediate: true },
)

const selected = computed(
  () => rows.value.find((row) => row.id === selectedId.value) ?? null,
)

function addTemplate(): void {
  const id = `draft_${Date.now()}`
  rows.value = [
    ...rows.value,
    {
      id,
      name: '新模板',
      media_type: 'movie',
      template: '{{ title }} ({{ year }})/{{ title }} ({{ year }}){{ ext }}',
      is_default: false,
    },
  ]
  selectedId.value = id
}

function removeRow(id: string): void {
  rows.value = rows.value.filter((row) => row.id !== id)
  if (selectedId.value === id) selectedId.value = rows.value[0]?.id ?? null
}

function deleteTemplate(): void {
  const row = selected.value
  if (!row) return
  if (row.id.startsWith('draft_')) {
    removeRow(row.id)
    return
  }
  ui.openConfirm({
    title: `删除模板「${row.name}」？`,
    text: '使用该模板的媒体库将回落到该媒体类型的默认模板；删除后不可恢复。',
    confirmLabel: '删除',
    danger: true,
    onConfirm: () => {
      void (async () => {
        try {
          await apiRequest(`/api/settings/templates/${row.id}`, { method: 'DELETE' })
          await queryClient.invalidateQueries({ queryKey: ['settings'] })
          ui.pushToast('已删除模板', 'success')
        } catch (error) {
          ui.pushToast(error instanceof Error ? error.message : '删除模板失败', 'danger')
        }
      })()
    },
  })
}

async function save(): Promise<void> {
  try {
    await apiRequest('/api/settings/templates', {
      method: 'PUT',
      body: rows.value.map((row) => ({
        id: row.id.startsWith('draft_') ? null : row.id,
        name: row.name,
        media_type: row.media_type,
        template: row.template,
        is_default: row.is_default,
      })),
    })
    await queryClient.invalidateQueries({ queryKey: ['settings'] })
    ui.pushToast('命名模板已保存', 'success')
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '保存模板失败', 'danger')
  }
}
</script>

<template>
  <section class="rounded-xl border border-white/8 bg-base-200 p-5">
    <div class="mb-4 flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 class="text-lg font-semibold">命名模板</h2>
        <p class="text-xs text-base-content/40">使用 Jinja2 风格变量；保存前可实时预览。</p>
      </div>
      <div class="flex gap-2">
        <button class="btn btn-outline btn-sm" type="button" @click="addTemplate">
          <Icon name="plus" :size="14" /> 新增模板
        </button>
        <button class="btn btn-primary btn-sm" type="button" @click="save">保存模板</button>
      </div>
    </div>

    <div class="mb-4 flex flex-wrap gap-1.5">
      <button
        v-for="row in rows"
        :key="row.id"
        class="rounded-lg border px-2.5 py-1.5 text-[11.5px] font-semibold"
        :class="selectedId === row.id ? 'border-primary/40 bg-primary/10 text-[#8fe0ff]' : 'border-white/8 bg-base-300 text-base-content/50'"
        type="button"
        @click="selectedId = row.id"
      >
        {{ row.name }}
      </button>
    </div>

    <div v-if="selected" class="grid gap-3">
      <div class="grid grid-cols-2 gap-3 max-sm:grid-cols-1">
        <label class="field">
          <span>模板名称</span>
          <input v-model="selected.name" class="input input-bordered w-full" />
        </label>
        <label class="field">
          <span>媒体类型</span>
          <select v-model="selected.media_type" class="select select-bordered w-full">
            <option value="movie">电影</option>
            <option value="tv">电视剧</option>
            <option value="anime">动漫</option>
          </select>
        </label>
      </div>
      <label class="field">
        <span>模板</span>
        <textarea v-model="selected.template" class="textarea mono min-h-[120px] w-full" rows="5"></textarea>
        <span class="hint">变量：title、original_title、year、season、episode、episode_title、ext、resolution、group</span>
      </label>
      <div class="flex flex-wrap items-center justify-between gap-3">
        <label class="flex items-center gap-2 text-xs text-base-content/60">
          <input v-model="selected.is_default" type="checkbox" class="checkbox checkbox-primary checkbox-sm" />
          设为该媒体类型的默认模板
        </label>
        <button class="btn btn-ghost btn-sm text-error" type="button" @click="deleteTemplate">
          <Icon name="trash" :size="14" /> 删除模板
        </button>
      </div>
      <div class="rounded-xl border border-white/8 bg-[#0b0e13] p-3">
        <div class="mb-1 text-[10.5px] text-base-content/40">实时预览</div>
        <pre class="whitespace-pre-wrap break-words font-mono text-[11.5px] text-[#c8d4e2]">{{ previewTemplate(selected.template) }}</pre>
      </div>
    </div>
    <p v-else class="py-10 text-center text-xs text-base-content/40">还没有命名模板。</p>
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
