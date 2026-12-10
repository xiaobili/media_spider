<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import AboutSection from '@/components/settings/AboutSection.vue'
import EmbySection from '@/components/settings/EmbySection.vue'
import EndpointsSection from '@/components/settings/EndpointsSection.vue'
import NotificationsSection from '@/components/settings/NotificationsSection.vue'
import ProvidersSection from '@/components/settings/ProvidersSection.vue'
import TemplatesSection from '@/components/settings/TemplatesSection.vue'
import Icon from '@/components/Icon.vue'

const route = useRoute()
const router = useRouter()

const sections = [
  ['endpoints', '端点', 'link'],
  ['providers', 'Provider', 'sparkle'],
  ['templates', '命名模板', 'edit'],
  ['emby', 'Emby / Jellyfin', 'tv'],
  ['notifications', '通知', 'activity'],
  ['about', '关于', 'settings'],
] as const

const active = computed(() => {
  const value = String(route.params.section ?? 'endpoints')
  return sections.some(([key]) => key === value) ? value : 'endpoints'
})

function selectSection(section: string): void {
  void router.push({ name: 'settings', params: { section } })
}
</script>

<template>
  <div class="mx-auto max-w-[1600px] px-[max(16px,env(safe-area-inset-left,0px))] pb-16 pt-7">
    <div class="mb-5">
      <p class="eyebrow">设置</p>
      <h1 class="text-3xl font-bold leading-tight">设置</h1>
      <p class="mt-1 text-xs text-base-content/40">
        单用户 · 内网部署 · 密钥只显示“已配置”，不回显明文。
      </p>
    </div>

    <div class="grid grid-cols-[190px_minmax(0,1fr)] items-start gap-4.5 max-md:grid-cols-1">
      <nav class="flex flex-col gap-1 md:sticky md:top-[86px] max-md:flex-row max-md:overflow-x-auto" aria-label="设置分区">
        <button
          v-for="[key, label, icon] in sections"
          :key="key"
          class="flex items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs font-semibold"
          :class="active === key ? 'bg-primary/10 text-[#8fe0ff]' : 'text-base-content/40 hover:bg-base-200 hover:text-base-content/60'"
          type="button"
          @click="selectSection(key)"
        >
          <Icon :name="icon" :size="15" />
          <span class="whitespace-nowrap">{{ label }}</span>
        </button>
      </nav>

      <div class="min-w-0">
        <EndpointsSection v-if="active === 'endpoints'" />
        <ProvidersSection v-else-if="active === 'providers'" />
        <TemplatesSection v-else-if="active === 'templates'" />
        <EmbySection v-else-if="active === 'emby'" />
        <NotificationsSection v-else-if="active === 'notifications'" />
        <AboutSection v-else />
      </div>
    </div>
  </div>
</template>
