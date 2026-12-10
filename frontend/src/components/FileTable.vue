<script setup lang="ts">
import type { ItemFileDTO } from '@/api/types'
import { formatBytes } from '@/lib/format'

const props = defineProps<{ files: ItemFileDTO[]; root?: string | null }>()

function displayPath(path: string): string {
  const root = (props.root ?? '/').replace(/\/$/, '')
  return `${root}${path}` || '/'
}

const ROLE_LABELS: Record<string, string> = {
  video: '视频',
  subtitle: '字幕',
  nfo: 'NFO',
  poster: '海报',
  fanart: '背景',
  strm: 'STRM',
  other: '其他',
}
</script>

<template>
  <div class="overflow-x-auto rounded-xl border border-white/8 bg-base-200">
    <table class="table table-sm min-w-[640px]">
      <thead>
        <tr><th>角色</th><th>路径</th><th>大小</th><th>状态</th></tr>
      </thead>
      <tbody>
        <tr v-for="file in files" :key="file.id">
          <td><span class="chip">{{ ROLE_LABELS[file.role] ?? file.role }}</span></td>
          <td class="mono max-w-[420px] break-all text-[10.5px]">{{ displayPath(file.path) }}</td>
          <td class="mono">{{ formatBytes(file.size) }}</td>
          <td>
            <span v-if="file.missing_since" class="badge badge-sm tone-brown border">源缺失</span>
            <span v-else class="text-[11px] text-success">正常</span>
          </td>
        </tr>
      </tbody>
    </table>
    <div v-if="!files.length" class="px-4 py-8 text-center text-xs text-base-content/40">
      没有媒体文件记录。
    </div>
  </div>
</template>

<style scoped>
.chip {
  display: inline-flex;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.08);
  background: #171c24;
  padding: 2px 7px;
  font-size: 10.5px;
  font-weight: 600;
  color: rgba(242, 245, 249, 0.6);
}
</style>
