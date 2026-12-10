import type { ChangeOpDTO, ChangeSetDTO, ItemSummaryDTO } from '@/api/types'

export interface ReviewGroup {
  key: string
  top: ItemSummaryDTO | null
  items: ItemSummaryDTO[]
  operations: ChangeOpDTO[]
}

const ROLE_LABELS: Record<string, string> = {
  video: '视频',
  subtitle: '字幕',
  nfo: 'NFO',
  poster: '海报',
  fanart: '背景',
  strm: 'STRM',
  other: '其他',
  movie_nfo: '电影 NFO',
  episode_nfo: '单集 NFO',
  tvshow_nfo: '剧集 NFO',
}

const KIND_LABELS: Record<string, string> = {
  mkdir: '建目录',
  rename: '重命名',
  move: '移动',
  upload: '上传',
  write_text: '写入',
}

export function opLabel(op: ChangeOpDTO): string {
  const role = op.role ? ROLE_LABELS[op.role] : ''
  const kind = KIND_LABELS[op.kind] ?? op.kind
  return role ? `${role} · ${kind}` : kind
}

export function groupOperations(changeset: ChangeSetDTO): ReviewGroup[] {
  const byId = new Map(
    (changeset.items ?? []).map((item) => [item.id, item]),
  )

  function findTop(itemId: string | null): ItemSummaryDTO | null {
    let current = itemId ? byId.get(itemId) : undefined
    const seen = new Set<string>()
    while (current) {
      if (current.kind === 'movie' || current.kind === 'tv') return current
      if (seen.has(current.id)) return null
      seen.add(current.id)
      current = current.parent_id ? byId.get(current.parent_id) : undefined
    }
    return null
  }

  const groups = new Map<string, ReviewGroup>()
  for (const operation of changeset.operations) {
    const top = findTop(operation.item_id)
    const key = top?.id ?? 'unknown'
    let group = groups.get(key)
    if (!group) {
      group = {
        key,
        top,
        items: top ? [top] : [],
        operations: [],
      }
      groups.set(key, group)
    }
    group.operations.push(operation)
    const item = operation.item_id ? byId.get(operation.item_id) : undefined
    if (item && !group.items.some((entry) => entry.id === item.id)) {
      group.items.push(item)
    }
  }
  return [...groups.values()]
}
