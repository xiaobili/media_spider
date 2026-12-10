<script setup lang="ts">
import { computed, shallowRef } from 'vue'

import type { ItemDetailDTO } from '@/api/types'
import Icon from '@/components/Icon.vue'
import { renderTemplatePreview } from '@/lib/templatePreview'
import { useUiStore } from '@/stores/ui'

const props = defineProps<{ item: ItemDetailDTO; template: string }>()
const ui = useUiStore()
const tab = shallowRef<'rename' | 'nfo' | 'strm'>('rename')

function escapeXml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

const renameContent = computed(() =>
  renderTemplatePreview(props.template, props.item),
)

const nfoContent = computed(() => {
  const metadata = props.item.metadata
  const title = metadata?.title ?? props.item.matched_title ?? props.item.title ?? ''
  const original = metadata?.original_title ?? props.item.original_title ?? ''
  const providerId = props.item.provider_id ?? metadata?.provider_id ?? ''
  if (props.item.kind === 'episode') {
    return `<?xml version="1.0" encoding="utf-8"?>
<episodedetails>
  <title>${escapeXml(title)}</title>
  <season>${props.item.season ?? 1}</season>
  <episode>${props.item.episode_start ?? 1}</episode>
  <plot>${escapeXml(metadata?.overview ?? '')}</plot>
</episodedetails>`
  }
  if (props.item.kind === 'tv') {
    return `<?xml version="1.0" encoding="utf-8"?>
<tvshow>
  <title>${escapeXml(title)}</title>
  <originaltitle>${escapeXml(original)}</originaltitle>
  <year>${props.item.year ?? metadata?.year ?? ''}</year>
  <plot>${escapeXml(metadata?.overview ?? '')}</plot>
  <uniqueid type="${props.item.provider ?? 'tmdb'}" default="true">${escapeXml(providerId)}</uniqueid>
</tvshow>`
  }
  return `<?xml version="1.0" encoding="utf-8"?>
<movie>
  <title>${escapeXml(title)}</title>
  <originaltitle>${escapeXml(original)}</originaltitle>
  <year>${props.item.year ?? metadata?.year ?? ''}</year>
  <plot>${escapeXml(metadata?.overview ?? '')}</plot>
  <uniqueid type="${props.item.provider ?? 'tmdb'}" default="true">${escapeXml(providerId)}</uniqueid>
</movie>`
})

const strmContent = computed(
  () => `http://mediaspider.local/api/stream/ms_${props.item.id}_demo`,
)

const content = computed(() =>
  tab.value === 'rename' ? renameContent.value : tab.value === 'nfo' ? nfoContent.value : strmContent.value,
)

async function copy(): Promise<void> {
  try {
    await navigator.clipboard.writeText(content.value)
    ui.pushToast('已复制到剪贴板', 'success')
  } catch {
    ui.pushToast('无法访问剪贴板，请手动选择文本。', 'warning')
  }
}
</script>

<template>
  <section class="rounded-xl border border-white/8 bg-base-200 p-4">
    <div class="mb-3 flex items-center justify-between gap-3">
      <h2 class="text-[15px] font-semibold">预览</h2>
      <span class="text-[11px] text-base-content/40">前端预览 · 实际以后端为准</span>
    </div>
    <div class="mb-2.5 flex flex-wrap gap-1.5">
      <button
        v-for="[key, label] in [['rename', '重命名'], ['nfo', 'NFO'], ['strm', 'STRM']] as const"
        :key="key"
        class="rounded-[7px] border px-2.5 py-1 text-[11.5px] font-semibold"
        :class="tab === key ? 'border-primary/40 bg-primary/13 text-[#8fe0ff]' : 'border-white/8 bg-base-200 text-base-content/40'"
        type="button"
        @click="tab = key"
      >
        {{ label }}
      </button>
    </div>
    <pre class="max-h-[320px] overflow-auto whitespace-pre-wrap break-words rounded-[10px] border border-white/8 bg-[#0b0e13] p-3.5 font-mono text-[11.5px] leading-relaxed text-[#c8d4e2]">{{ content }}</pre>
    <div class="mt-3">
      <button class="btn btn-outline btn-sm" type="button" @click="copy">
        <Icon name="copy" :size="14" /> 复制内容
      </button>
    </div>
  </section>
</template>
