<script setup lang="ts">
import { computed } from 'vue'
import { onBeforeUnmount, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import Icon from '@/components/Icon.vue'
import { useLibrariesQuery } from '@/api/queries'
import { useAuthStore } from '@/stores/auth'
import { useUiStore } from '@/stores/ui'

const auth = useAuthStore()
const ui = useUiStore()
const router = useRouter()
const route = useRoute()
const librariesQuery = useLibrariesQuery()

const libraries = computed(() => librariesQuery.data.value?.items ?? [])
const avatar = computed(() => (auth.user?.username ?? '?').slice(0, 1).toUpperCase())
const onLibraryRoute = computed(
  () => route.name === 'library' || route.name === 'review',
)

function closeAndGo(name: string, params?: Record<string, string>): void {
  ui.closeMenus()
  void router.push({ name, params })
}

function goHome(): void {
  ui.closeMenus()
  void router.push({ name: 'home' })
}

function addLibrary(): void {
  ui.closeMenus()
  ui.pushToast('媒体库向导将在后续步骤接通', 'info')
}

async function logout(): Promise<void> {
  ui.closeMenus()
  await auth.logout()
  ui.pushToast('已退出登录', 'info')
  await router.push({ name: 'login' })
}

function onDocumentClick(): void {
  ui.closeMenus()
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') ui.closeMenus()
}

onMounted(() => {
  document.addEventListener('click', onDocumentClick)
  document.addEventListener('keydown', onKeydown)
})
onBeforeUnmount(() => {
  document.removeEventListener('click', onDocumentClick)
  document.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <header
    class="sticky top-0 z-30 border-b border-white/8 bg-[rgba(10,12,16,0.84)] backdrop-blur-[18px]"
  >
    <div
      class="mx-auto flex h-16 max-w-[1600px] items-center gap-3.5 px-[max(16px,env(safe-area-inset-left,0px))]"
    >
      <button
        class="flex shrink-0 items-center gap-2.5 rounded-lg px-1 py-1.5"
        type="button"
        aria-label="回到首页"
        @click.stop="goHome"
      >
        <span class="brand-mark" aria-hidden="true"></span>
        <span class="text-base font-bold tracking-tight">MediaSpider</span>
        <span
          class="hidden whitespace-nowrap rounded-full border border-primary/30 bg-primary/10 px-2 py-0.5 text-[10px] font-semibold tracking-[0.06em] text-primary sm:inline"
        >
          v0.2
        </span>
      </button>

      <nav class="hidden items-center gap-0.5 md:flex" aria-label="主导航">
        <button
          class="rounded-lg px-3 py-2 text-[13px] font-medium"
          :class="route.name === 'home' ? 'bg-white/6 text-base-content' : 'text-base-content/60 hover:bg-base-200 hover:text-base-content'"
          type="button"
          @click.stop="goHome"
        >
          首页
        </button>
        <div class="relative">
          <button
            class="inline-flex items-center gap-1.5 rounded-lg px-3 py-2 text-[13px] font-medium"
            :class="onLibraryRoute ? 'bg-white/6 text-base-content' : 'text-base-content/60 hover:bg-base-200 hover:text-base-content'"
            type="button"
            :aria-expanded="ui.menu === 'library'"
            @click.stop="ui.setMenu('library')"
          >
            媒体库 <Icon name="chevronDown" :size="14" />
          </button>
          <div
            v-if="ui.menu === 'library'"
            class="absolute left-0 top-[calc(100%+8px)] z-40 min-w-[220px] rounded-xl border border-white/15 bg-base-200 p-1.5 shadow-2xl"
            @click.stop
          >
            <div class="px-2.5 pb-1 pt-1.5 text-[10px] uppercase tracking-[0.08em] text-base-content/40">
              我的媒体库
            </div>
            <button
              v-for="library in libraries"
              :key="library.id"
              class="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] text-base-content/70 hover:bg-base-300 hover:text-base-content"
              type="button"
              @click="closeAndGo('library', { libraryId: library.id })"
            >
              <span class="h-1.5 w-1.5 rounded-full bg-primary"></span>
              <span class="flex-1 truncate">{{ library.name }}</span>
              <span class="text-[10px] text-base-content/40">
                {{ library.stats.review_count || '' }}
              </span>
            </button>
            <div class="my-1 h-px bg-white/8"></div>
            <button
              class="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] text-base-content/70 hover:bg-base-300 hover:text-base-content"
              type="button"
              @click="addLibrary"
            >
              <Icon name="plus" :size="15" /> 添加媒体库
            </button>
          </div>
        </div>
      </nav>

      <div class="flex-1"></div>

      <button
        class="hidden h-9 min-w-[230px] max-w-[340px] items-center gap-2 rounded-[10px] border border-white/8 bg-base-200 px-2.5 text-left text-[12.5px] text-base-content/40 hover:border-white/15 hover:text-base-content/60 lg:flex"
        type="button"
        aria-label="搜索"
        @click.stop="ui.openSearch()"
      >
        <Icon name="search" :size="16" />
        <span>搜索影片、剧集…</span>
        <kbd class="ml-auto rounded border border-white/8 bg-base-300 px-1.5 text-[10px]">⌘K</kbd>
      </button>

      <button
        class="btn btn-ghost btn-sm btn-square relative"
        type="button"
        aria-label="查看活动"
        @click.stop="closeAndGo('activity')"
      >
        <Icon name="activity" :size="20" />
      </button>

      <div class="relative">
        <button
          class="flex h-9 w-9 items-center justify-center rounded-full border border-white/15 bg-gradient-to-br from-[#1f3a4a] to-[#23324a] text-[13px] font-bold"
          type="button"
          aria-label="用户菜单"
          :aria-expanded="ui.menu === 'user'"
          @click.stop="ui.setMenu('user')"
        >
          {{ avatar }}
        </button>
        <div
          v-if="ui.menu === 'user'"
          class="absolute right-0 top-[calc(100%+8px)] z-40 min-w-[200px] rounded-xl border border-white/15 bg-base-200 p-1.5 shadow-2xl"
          @click.stop
        >
          <div class="px-2.5 pb-1 pt-1.5 text-[10px] uppercase tracking-[0.08em] text-base-content/40">
            单用户 · {{ auth.user?.username ?? '管理员' }}
          </div>
          <button
            class="menu-row"
            type="button"
            @click="closeAndGo('settings')"
          >
            <Icon name="settings" :size="16" /> 设置
          </button>
          <button class="menu-row" type="button" @click="closeAndGo('activity')">
            <Icon name="activity" :size="16" /> 运行与活动
          </button>
          <div class="my-1 h-px bg-white/8"></div>
          <button class="menu-row text-error" type="button" @click="logout">
            <Icon name="close" :size="15" /> 退出登录
          </button>
        </div>
      </div>
    </div>
  </header>
</template>

<style scoped>
.brand-mark {
  position: relative;
  width: 24px;
  height: 24px;
  border-radius: 7px;
  background: linear-gradient(135deg, #00a4dc, #7bd0ee 60%, #5b9dff);
  box-shadow: 0 0 22px rgba(0, 164, 220, 0.35);
  transform: rotate(-8deg);
}

.brand-mark::after {
  content: '';
  position: absolute;
  inset: 6px;
  border-radius: 3px;
  background: #0a0c10;
  transform: rotate(18deg);
}

.menu-row {
  display: flex;
  width: 100%;
  align-items: center;
  gap: 9px;
  border-radius: 8px;
  padding: 8px 10px;
  text-align: left;
  font-size: 13px;
  color: rgba(242, 245, 249, 0.7);
}

.menu-row:hover {
  background: #1f2631;
  color: #f2f5f9;
}
</style>
