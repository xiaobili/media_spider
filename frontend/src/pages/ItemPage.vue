<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'
import { useRoute, useRouter } from 'vue-router'

import { apiRequest } from '@/api/client'
import {
  useItemHistoryQuery,
  useItemQuery,
  useItemTreeQuery,
  useLibrariesQuery,
  useSettingsQuery,
} from '@/api/queries'
import type {
  CacheDeleteDTO,
  ChangeSetAckDTO,
  ItemDetailDTO,
  MatchChoice,
  RunAcceptedDTO,
} from '@/api/types'
import CandidateCard from '@/components/CandidateCard.vue'
import EmptyState from '@/components/EmptyState.vue'
import FileTable from '@/components/FileTable.vue'
import Icon from '@/components/Icon.vue'
import ItemHistoryList from '@/components/ItemHistoryList.vue'
import MatchModal from '@/components/MatchModal.vue'
import PosterArt from '@/components/PosterArt.vue'
import PreviewPanel from '@/components/PreviewPanel.vue'
import RenameModal from '@/components/RenameModal.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import { useChangesetPlan } from '@/composables/useChangesetPlan'
import { useProviderSearch } from '@/composables/useProviderSearch'
import { artColors } from '@/lib/art'
import { invalidateAfterCacheClear } from '@/lib/cacheInvalidation'
import { waitForChangeset } from '@/lib/changesetPoll'
import {
  confidenceClass,
  confidenceLabel,
  formatDateTime,
} from '@/lib/format'
import { episodeLabel, itemTitle, kindLabel } from '@/lib/item'
import { useUiStore } from '@/stores/ui'

const route = useRoute()
const router = useRouter()
const ui = useUiStore()
const queryClient = useQueryClient()
const { planChangeset } = useChangesetPlan()

const itemId = computed(() => String(route.params.itemId ?? ''))
const itemQuery = useItemQuery(itemId)
const treeQuery = useItemTreeQuery(itemId)
const historyQuery = useItemHistoryQuery(itemId)
const librariesQuery = useLibrariesQuery()
const settingsQuery = useSettingsQuery()

const item = computed(() => itemQuery.data.value ?? null)
const tree = computed(() => treeQuery.data.value ?? { seasons: [], episodes: [] })
const library = computed(
  () =>
    librariesQuery.data.value?.items.find(
      (entry) => entry.id === item.value?.library_id,
    ) ?? null,
)

const parentId = computed(() => item.value?.parent_id ?? '')
const parentQuery = useItemQuery(parentId)
const grandparentId = computed(() => parentQuery.data.value?.parent_id ?? '')
const grandparentQuery = useItemQuery(grandparentId)
const parent = computed(() => parentQuery.data.value ?? null)

const top = computed<ItemDetailDTO | null>(() => {
  const current = item.value
  if (!current) return null
  if (current.kind === 'movie' || current.kind === 'tv') return current
  const direct = parentQuery.data.value
  if (!direct) return null
  if (direct.kind === 'tv') return direct
  const grandparent = grandparentQuery.data.value
  return grandparent?.kind === 'tv' ? grandparent : direct
})
const topId = computed(() => top.value?.id ?? item.value?.id ?? '')
const candidates = computed(() => top.value?.candidates ?? [])
const {
  results: searchResults,
  searching,
  error: searchError,
  query: searchQuery,
  search: runSearch,
  reset: resetSearch,
} = useProviderSearch(topId)

const tab = shallowRef<
  'overview' | 'episodes' | 'candidates' | 'files' | 'preview' | 'history'
>('overview')
const matchOpen = shallowRef(false)
const renameOpen = shallowRef(false)

function openMatch(): void {
  resetSearch()
  matchOpen.value = true
}

function closeMatch(): void {
  matchOpen.value = false
  resetSearch()
}

watch(itemId, () => {
  tab.value = 'overview'
  matchOpen.value = false
  renameOpen.value = false
  resetSearch()
})

const backdropStyle = computed(() => {
  const [p1, p2] = artColors(item.value?.id ?? 'item')
  return { '--p1': p1, '--p2': p2 }
})

const kind = computed(() =>
  item.value ? kindLabel(item.value, library.value ?? undefined) : '',
)
const heroMeta = computed(() => {
  const current = item.value
  if (!current) return ''
  const parts = [current.original_title ?? current.metadata?.original_title]
  parts.push(String(current.year ?? current.metadata?.year ?? '—'))
  if (current.kind === 'tv') {
    parts.push(`${current.season_count ?? tree.value.seasons.length} 季`)
    parts.push(`${current.episode_count ?? tree.value.episodes.length} 集`)
  } else if (current.kind === 'episode') {
    parts.push(episodeLabel(current))
  }
  return parts.filter(Boolean).join(' · ')
})
const genres = computed(() => item.value?.metadata?.genres ?? item.value?.genres ?? [])
const overview = computed(
  () => item.value?.metadata?.overview ?? '',
)
const videoPath = computed(() => {
  const file = item.value?.files.find((entry) => entry.role === 'video')
  if (!file) return item.value?.display_path ?? ''
  const root = (library.value?.root_path ?? '/').replace(/\/$/, '')
  return `${root}${file.path}` || '/'
})
const templateText = computed(() => {
  const templates = settingsQuery.data.value?.templates ?? []
  const chosen = templates.find(
    (template) => template.id === library.value?.naming_template_id,
  )
  if (chosen) return chosen.template
  const byType =
    templates.find(
      (template) =>
        template.media_type === library.value?.media_type && template.is_default,
    ) ?? templates.find((template) => template.media_type === library.value?.media_type)
  return byType?.template ?? '{{ title }} ({{ year }})/{{ title }} ({{ year }}){{ ext }}'
})

const backTarget = computed(() => {
  if (item.value?.kind === 'episode' && top.value) {
    return {
      name: 'item',
      params: { itemId: top.value.id },
      label: itemTitle(top.value),
    }
  }
  if (parent.value) {
    return {
      name: 'item',
      params: { itemId: parent.value.id },
      label: itemTitle(parent.value),
    }
  }
  return {
    name: 'library',
    params: { libraryId: item.value?.library_id ?? '' },
    label: library.value?.name ?? '媒体库',
  }
})

async function invalidateItem(): Promise<void> {
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: ['item'] }),
    queryClient.invalidateQueries({ queryKey: ['item-tree'] }),
    queryClient.invalidateQueries({ queryKey: ['item-history'] }),
    queryClient.invalidateQueries({ queryKey: ['items'] }),
    queryClient.invalidateQueries({ queryKey: ['libraries'] }),
  ])
}

async function startRun(action: 'scan' | 'rescrape'): Promise<void> {
  try {
    const run = await apiRequest<RunAcceptedDTO>(
      `/api/items/${topId.value}/${action}`,
      { method: 'POST' },
    )
    ui.pushToast(action === 'scan' ? '已开始扫描本条目' : '已开始重新刮削', 'info')
    await router.push({ name: 'activity', query: { run: run.id } })
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '操作失败', 'danger')
  }
}

async function plan(): Promise<void> {
  if (!item.value) return
  const libraryId = item.value.library_id
  const changeset = await planChangeset(libraryId, [topId.value])
  if (!changeset) return
  ui.pushToast('变更单已生成', 'success')
  await router.push({
    name: 'review',
    params: {
      libraryId,
      changesetId: changeset.id,
    },
  })
}

async function chooseCandidate(choice: MatchChoice): Promise<void> {
  try {
    await apiRequest(`/api/items/${topId.value}/match`, {
      method: 'POST',
      body: { provider: choice.provider, provider_id: choice.provider_id },
    })
    await invalidateItem()
    matchOpen.value = false
    resetSearch()
    ui.pushToast(`已匹配到「${choice.title}」`, 'success')
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '匹配失败', 'danger')
  }
}

async function toggleIgnore(): Promise<void> {
  if (!item.value) return
  const action = item.value.status === 'ignored' ? 'restore' : 'ignore'
  try {
    await apiRequest(`/api/items/${item.value.id}/${action}`, { method: 'POST' })
    await invalidateItem()
    ui.pushToast(action === 'ignore' ? '已忽略条目' : '已恢复条目', 'success')
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '操作失败', 'danger')
  }
}

function clearItemCache(): void {
  const current = item.value
  if (!current) return
  ui.openConfirm({
    title: `删除「${itemTitle(current)}」的数据库缓存？`,
    text: '将删除该条目及其单集在本地数据库中的记录、匹配候选及人工匹配记录，不会删除端点或磁盘上的媒体文件；下次识别将重新扫描。',
    confirmLabel: '删除缓存',
    danger: true,
    onConfirm: () => {
      void (async () => {
        try {
          const result = await apiRequest<CacheDeleteDTO>(
            `/api/items/${current.id}/cache`,
            { method: 'DELETE' },
          )
          await invalidateAfterCacheClear(queryClient, {
            libraryId: current.library_id,
            deletedItemId: current.id,
          })
          ui.pushToast(`已删除 ${result.deleted_items} 个条目的数据库缓存`, 'success')
          await router.push({
            name: 'library',
            params: { libraryId: current.library_id },
          })
        } catch (error) {
          ui.pushToast(error instanceof Error ? error.message : '删除数据库缓存失败', 'danger')
        }
      })()
    },
  })
}

async function applyItem(action: 'apply' | 'undo'): Promise<void> {
  if (!item.value) return
  try {
    const ack = await apiRequest<ChangeSetAckDTO>(
      `/api/items/${item.value.id}/${action}`,
      { method: 'POST' },
    )
    ui.pushToast(action === 'apply' ? '正在应用条目…' : '正在撤销条目…', 'info')
    const result = await waitForChangeset(ack.id)
    await invalidateItem()
    if (result.status === 'failed') {
      ui.pushToast('条目操作失败，请查看变更单日志。', 'danger')
    } else if (result.status === 'partially_applied') {
      ui.pushToast('条目操作部分完成，请查看变更单。', 'warning')
    } else {
      ui.pushToast(action === 'apply' ? '条目已应用' : '条目已撤销', 'success')
    }
  } catch (error) {
    ui.pushToast(error instanceof Error ? error.message : '操作失败', 'danger')
  }
}

function requestRename(): void {
  if (!item.value) return
  if (item.value.kind !== 'movie' && item.value.kind !== 'episode') {
    ui.pushToast('剧集重命名请通过生成变更单完成。', 'info')
    return
  }
  renameOpen.value = true
}

async function openEmby(): Promise<void> {
  const baseUrl = settingsQuery.data.value?.emby.base_url
  if (!baseUrl) {
    ui.pushToast('尚未配置 Emby 地址。', 'warning')
    return
  }
  window.open(baseUrl, '_blank', 'noopener')
}

async function copyPath(): Promise<void> {
  if (!item.value) return
  try {
    await navigator.clipboard.writeText(item.value.display_path)
    ui.pushToast('已复制到剪贴板', 'success')
  } catch {
    ui.pushToast('无法访问剪贴板，请手动选择文本。', 'warning')
  }
}

function openEpisode(episodeId: string): void {
  void router.push({ name: 'item', params: { itemId: episodeId } })
}
</script>

<template>
  <div class="mx-auto max-w-[1600px] px-[max(16px,env(safe-area-inset-left,0px))] pb-16 pt-7">
    <div v-if="itemQuery.isPending.value" class="flex items-center gap-2 py-16 text-sm text-base-content/50">
      <span class="loading loading-spinner loading-sm"></span> 加载条目…
    </div>

    <EmptyState
      v-else-if="!item"
      title="条目不存在"
      text="这个条目可能已被删除，或链接不正确。"
    >
      <template #icon><Icon name="film" :size="24" /></template>
      <button class="btn btn-primary btn-sm" type="button" @click="router.push({ name: 'home' })">
        返回首页
      </button>
    </EmptyState>

    <template v-else>
      <button
        class="mb-2.5 inline-flex items-center gap-1.5 text-xs font-semibold text-base-content/60 hover:text-primary"
        type="button"
        @click="router.push(backTarget)"
      >
        <Icon name="arrowLeft" :size="16" /> {{ backTarget.label }}
      </button>

      <div
        v-if="item.status === 'missing'"
        class="mb-3.5 flex items-start gap-2 rounded-lg border border-warning/20 bg-warning/[0.08] px-3 py-2 text-[11.5px] text-warning"
      >
        <Icon name="alert" :size="14" />
        源文件已从端点消失，已标记 <span class="mono">missing</span>；默认列表与计划排除，文件回归后会重新识别。
      </div>

      <section
        class="item-hero relative mb-4 overflow-hidden rounded-[20px] border border-white/8 bg-base-200"
        :style="backdropStyle"
      >
        <div class="hero-backdrop absolute inset-0 opacity-55"></div>
        <div class="relative flex items-end gap-6 px-6 pb-6 pt-8 max-sm:flex-col max-sm:items-start max-sm:gap-3.5 max-sm:px-4 max-sm:py-5">
          <div class="w-[190px] shrink-0 max-sm:w-[112px]">
            <PosterArt
              :item-id="item.id"
              :title="itemTitle(item)"
              :poster-url="item.poster_url"
              :kind-label="kind"
            />
          </div>
          <div class="min-w-0 flex-1 pb-0.5">
            <div class="mb-1 text-[10.5px] font-bold uppercase tracking-[0.1em] text-[#9fe3ff]">
              {{ kind }} · {{ library?.name ?? '媒体库' }}
            </div>
            <h1 class="text-[clamp(26px,3.2vw,44px)] font-bold leading-[1.06] tracking-tight [text-shadow:0_4px_26px_rgba(0,0,0,0.45)]">
              {{ itemTitle(item) }}
            </h1>
            <div class="mb-2.5 text-[13px] text-base-content/60">{{ heroMeta }}</div>
            <div class="mb-2.5 flex flex-wrap items-center gap-1.5">
              <StatusBadge :status="item.status" />
              <span v-if="item.status !== 'missing'" class="chip">
                <Icon name="sparkle" :size="12" /> 置信度
                <span class="mono text-base-content">{{ item.confidence ?? '—' }}</span>
              </span>
              <span v-if="item.metadata?.rating" class="chip">★ {{ item.metadata.rating }}</span>
              <span v-if="item.metadata?.runtime_minutes" class="chip">
                {{ item.metadata.runtime_minutes }} 分钟
              </span>
              <span v-if="genres.length" class="chip">{{ genres.join(' / ') }}</span>
            </div>
            <p v-if="overview" class="mb-3.5 line-clamp-3 max-w-[72ch] text-[13px] leading-relaxed text-base-content/60">
              {{ overview }}
            </p>
            <p v-if="item.kind === 'tv'" class="mb-3 text-xs text-base-content/40">
              整部剧只发起一次刮削任务；单集信息由剧集详情分发，不逐集请求 Provider。
            </p>
            <p v-else-if="item.kind === 'episode'" class="mb-3 text-xs text-base-content/40">
              该单集复用剧集级匹配与刮削结果。
            </p>
            <div class="flex flex-wrap gap-2">
              <template v-if="item.status !== 'missing'">
                <button class="btn btn-outline btn-sm" type="button" @click="startRun('scan')">
                  <Icon name="folder" :size="16" /> {{ item.kind === 'movie' ? '扫描本条目' : '扫描全部单集' }}
                </button>
                <button class="btn btn-primary btn-sm" type="button" @click="startRun('rescrape')">
                  <Icon name="refresh" :size="16" /> 重新刮削{{ item.kind === 'movie' ? '' : '（整部剧）' }}
                </button>
                <button class="btn btn-outline btn-sm" type="button" @click="plan">
                  <Icon name="arrowDown" :size="16" /> 生成变更单
                </button>
                <button class="btn btn-outline btn-sm" type="button" @click="openMatch">
                  <Icon name="search" :size="16" /> 手动匹配
                </button>
                <button
                  v-if="item.kind === 'movie' || item.kind === 'episode'"
                  class="btn btn-ghost btn-sm"
                  type="button"
                  @click="requestRename"
                >
                  <Icon name="scissors" :size="16" /> 重命名
                </button>
                <button class="btn btn-ghost btn-sm" type="button" @click="openEmby">
                  <Icon name="external" :size="16" /> 在 Emby 中打开
                </button>
                <button
                  v-if="item.status === 'applied'"
                  class="btn btn-error btn-outline btn-sm"
                  type="button"
                  @click="applyItem('undo')"
                >
                  <Icon name="refresh" :size="16" /> 撤销
                </button>
                <button
                  v-else
                  class="btn btn-outline btn-sm"
                  type="button"
                  @click="applyItem('apply')"
                >
                  应用条目
                </button>
              </template>
              <button
                class="btn btn-outline btn-sm"
                :class="item.status === 'ignored' ? '' : 'text-error'"
                type="button"
                @click="toggleIgnore"
              >
                <Icon :name="item.status === 'ignored' ? 'refresh' : 'x'" :size="16" />
                {{ item.status === 'ignored' ? '恢复条目' : '忽略条目' }}
              </button>
              <button
                v-if="item.kind === 'movie' || item.kind === 'tv'"
                class="btn btn-outline btn-sm text-error"
                type="button"
                @click="clearItemCache"
              >
                <Icon name="trash" :size="16" /> 删除数据库缓存
              </button>
            </div>
          </div>
        </div>
      </section>

      <div class="tabs tabs-border mb-4" role="tablist">
        <button class="tab" :class="tab === 'overview' ? 'tab-active' : ''" type="button" @click="tab = 'overview'">概览</button>
        <button v-if="item.kind === 'tv'" class="tab" :class="tab === 'episodes' ? 'tab-active' : ''" type="button" @click="tab = 'episodes'">
          单集 <span class="tab-count">{{ tree.episodes.length }}</span>
        </button>
        <button class="tab" :class="tab === 'candidates' ? 'tab-active' : ''" type="button" @click="tab = 'candidates'">
          匹配候选 <span class="tab-count">{{ candidates.length }}</span>
        </button>
        <button class="tab" :class="tab === 'files' ? 'tab-active' : ''" type="button" @click="tab = 'files'">
          文件 <span class="tab-count">{{ item.files.length }}</span>
        </button>
        <button class="tab" :class="tab === 'preview' ? 'tab-active' : ''" type="button" @click="tab = 'preview'">预览</button>
        <button class="tab" :class="tab === 'history' ? 'tab-active' : ''" type="button" @click="tab = 'history'">
          整理记录 <span class="tab-count">{{ historyQuery.data.value?.entries.length ?? 0 }}</span>
        </button>
      </div>

      <template v-if="tab === 'overview'">
        <div class="grid grid-cols-2 gap-3.5 max-md:grid-cols-1">
          <section class="rounded-xl border border-white/8 bg-base-200 p-4">
            <div class="mb-3 flex items-center justify-between gap-3">
              <h2 class="text-[15px] font-semibold">解析结果</h2>
              <button class="link-btn" type="button" @click="copyPath">
                <Icon name="copy" :size="14" /> 复制路径
              </button>
            </div>
            <dl class="grid grid-cols-[112px_1fr] gap-x-3 gap-y-1.5 text-xs">
              <dt class="text-base-content/40">源路径</dt><dd class="mono break-all text-[11px]">{{ videoPath }}</dd>
              <dt class="text-base-content/40">解析标题</dt><dd>{{ item.title ?? '—' }}</dd>
              <dt class="text-base-content/40">原名</dt><dd>{{ item.original_title ?? item.metadata?.original_title ?? '—' }}</dd>
              <dt class="text-base-content/40">年份</dt><dd class="mono">{{ item.year ?? '—' }}</dd>
              <dt class="text-base-content/40">季 / 集</dt><dd class="mono">{{ item.kind === 'episode' ? episodeLabel(item) : item.kind === 'tv' ? `${item.season_count ?? tree.seasons.length} 季 · ${item.episode_count ?? tree.episodes.length} 集` : '—' }}</dd>
              <dt class="text-base-content/40">上次扫描</dt><dd>{{ formatDateTime(item.updated_at) }}</dd>
              <dt class="text-base-content/40">解析警告</dt><dd>{{ item.status === 'failed' ? '年份与候选不匹配，建议人工确认' : '无' }}</dd>
            </dl>
          </section>
          <section class="rounded-xl border border-white/8 bg-base-200 p-4">
            <div class="mb-3 flex items-center justify-between gap-3">
              <h2 class="text-[15px] font-semibold">匹配结果</h2>
              <StatusBadge :status="item.status" />
            </div>
            <dl class="grid grid-cols-[112px_1fr] gap-x-3 gap-y-1.5 text-xs">
              <dt class="text-base-content/40">Provider</dt><dd>{{ item.provider ?? '—' }}</dd>
              <dt class="text-base-content/40">Provider ID</dt><dd class="mono">{{ item.provider_id ?? '—' }}</dd>
              <dt class="text-base-content/40">匹配标题</dt><dd>{{ item.matched_title ?? item.metadata?.title ?? '—' }}</dd>
              <dt class="text-base-content/40">置信度</dt>
              <dd>
                <span class="mono" :class="`confidence-${confidenceClass(item.confidence)}`">{{ item.confidence ?? '—' }}</span>
                · {{ confidenceLabel(item.confidence) }}
              </dd>
              <dt class="text-base-content/40">类型匹配</dt><dd>{{ kind }}{{ item.kind === 'tv' ? '（剧集级）' : item.kind === 'episode' ? '（继承剧集）' : '' }}</dd>
            </dl>
          </section>
        </div>
        <section class="mt-3.5 rounded-xl border border-white/8 bg-base-200 p-4">
          <div class="mb-3 flex items-center justify-between gap-3">
            <h2 class="text-[15px] font-semibold">文件</h2>
            <span class="text-[11px] text-base-content/40">{{ item.status === 'applied' ? '元数据已写入' : item.status === 'missing' ? '源文件缺失' : '元数据待应用' }}</span>
          </div>
          <FileTable :files="item.files" :root="library?.root_path" />
        </section>
      </template>

      <section v-else-if="tab === 'episodes'" class="rounded-xl border border-white/8 bg-base-200 p-4">
        <div class="mb-3 flex items-center justify-between gap-3">
          <div>
            <h2 class="text-[15px] font-semibold">单集</h2>
            <p class="text-xs text-base-content/40">整部剧一次刮削，单集不产生独立 Provider 请求。</p>
          </div>
          <span class="chip">{{ tree.episodes.length }} 集</span>
        </div>
        <div class="overflow-x-auto rounded-xl border border-white/8">
          <table class="table table-sm min-w-[640px]">
            <thead><tr><th>季集</th><th>状态</th><th>置信度</th><th>源文件</th><th></th></tr></thead>
            <tbody>
              <tr v-for="episode in tree.episodes" :key="episode.id" class="cursor-pointer hover:bg-white/[0.035]" @click="openEpisode(episode.id)">
                <td class="mono">{{ episodeLabel(episode) }}</td>
                <td><StatusBadge :status="episode.status" /></td>
                <td><span class="mono" :class="`confidence-${confidenceClass(episode.confidence)}`">{{ episode.confidence ?? '—' }}</span></td>
                <td class="mono max-w-[260px] truncate text-[10.5px]">{{ episode.source_path }}</td>
                <td><button class="btn btn-ghost btn-sm" type="button" @click.stop="openEpisode(episode.id)">查看</button></td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="!tree.episodes.length" class="py-8 text-center text-xs text-base-content/40">没有单集。</p>
      </section>

      <section v-else-if="tab === 'candidates'">
        <div v-if="!candidates.length" class="rounded-xl border border-dashed border-white/15 px-4 py-12 text-center text-xs text-base-content/40">
          当前条目没有候选。请先运行识别或重新刮削。
        </div>
        <div v-else class="flex flex-col gap-2.5">
          <CandidateCard
            v-for="candidate in candidates"
            :key="candidate.id"
            :candidate="candidate"
            :selected="candidate.selected"
            @choose="chooseCandidate"
          />
        </div>
      </section>

      <section v-else-if="tab === 'files'" class="rounded-xl border border-white/8 bg-base-200 p-4">
        <div class="mb-3 flex items-center justify-between gap-3">
          <h2 class="text-[15px] font-semibold">媒体文件</h2>
          <span class="text-[11px] text-base-content/40">视频、字幕与生成文件</span>
        </div>
        <FileTable :files="item.files" :root="library?.root_path" />
      </section>

      <PreviewPanel v-else-if="tab === 'preview'" :item="item" :template="templateText" />

      <ItemHistoryList
        v-else
        :entries="historyQuery.data.value?.entries ?? []"
        :items="historyQuery.data.value?.items ?? []"
      />
    </template>

    <MatchModal
      :open="matchOpen"
      :item="top"
      :candidates="candidates"
      :search-results="searchResults"
      :searching="searching"
      :search-error="searchError"
      :search-query="searchQuery"
      @close="closeMatch"
      @search="runSearch"
      @choose="chooseCandidate"
    />
    <RenameModal
      :open="renameOpen"
      :item="item"
      :default-target="videoPath"
      @close="renameOpen = false"
      @renamed="invalidateItem"
    />
  </div>
</template>

<style scoped>
.item-hero .hero-backdrop {
  background:
    radial-gradient(90% 80% at 80% 0%, transparent 20%, rgba(10, 12, 16, 0.5)),
    linear-gradient(120deg, var(--p1), var(--p2));
}

.item-hero .hero-backdrop::after {
  content: '';
  position: absolute;
  inset: 0;
  background: linear-gradient(180deg, rgba(10, 12, 16, 0.15), rgba(10, 12, 16, 0.92) 78%);
}

.chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.08);
  background: #171c24;
  padding: 2px 8px;
  font-size: 11px;
  font-weight: 600;
  color: rgba(242, 245, 249, 0.6);
}

.tab-count {
  margin-left: 4px;
  border-radius: 999px;
  background: #1f2631;
  padding: 0 5px;
  font-size: 10.5px;
  color: rgba(242, 245, 249, 0.6);
}

.link-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-size: 12.5px;
  font-weight: 600;
  color: rgba(242, 245, 249, 0.6);
}

.link-btn:hover {
  color: #00a4dc;
}
</style>
