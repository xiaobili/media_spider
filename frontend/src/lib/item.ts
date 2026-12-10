import type { ItemSummaryDTO, LibraryDTO } from '@/api/types'

export function libraryTypeLabel(mediaType: LibraryDTO['media_type']): string {
  if (mediaType === 'movie') return '电影'
  if (mediaType === 'anime') return '动漫'
  return '电视剧'
}

export function kindLabel(
  item: ItemSummaryDTO,
  library?: LibraryDTO,
): string {
  if (item.kind === 'movie') return '电影'
  if (item.kind === 'tv') {
    return library?.media_type === 'anime' ? '动漫' : '电视剧'
  }
  if (item.kind === 'season') return '季'
  return '单集'
}

export function itemTitle(item: ItemSummaryDTO): string {
  if (item.matched_title) return item.matched_title
  if (item.title) return item.title
  const name = item.source_path.split('/').pop() ?? item.id
  return name.replace(/\.[^.]+$/, '')
}

export function episodeLabel(item: ItemSummaryDTO): string {
  const season = item.season ?? 1
  const episode = item.episode_start ?? 1
  return `S${String(season).padStart(2, '0')}E${String(episode).padStart(2, '0')}`
}

export function itemSubtitle(item: ItemSummaryDTO): string {
  const year = item.year ?? '—'
  if (item.kind === 'tv') {
    return `${year} · ${item.season_count ?? 0} 季 · ${item.episode_count ?? 0} 集`
  }
  if (item.kind === 'season') return `第 ${item.season ?? '—'} 季`
  if (item.kind === 'episode') return `${year} · ${episodeLabel(item)}`
  const genre = item.genres?.[0] ?? '—'
  return `${year} · ${genre}`
}
