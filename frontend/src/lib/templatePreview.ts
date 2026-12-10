import type { ItemDetailDTO } from '@/api/types'

function pad(value: number | null | undefined): string {
  return String(value ?? 1).padStart(2, '0')
}

export function renderTemplatePreview(
  template: string,
  item: ItemDetailDTO,
): string {
  const context: Record<string, string> = {
    title: item.metadata?.title ?? item.matched_title ?? item.title ?? '',
    original_title: item.metadata?.original_title ?? item.original_title ?? '',
    year: String(item.year ?? item.metadata?.year ?? ''),
    season: pad(item.season),
    episode: pad(item.episode_start),
    episode_end: pad(item.episode_end ?? item.episode_start),
    episode_title: item.metadata?.title ?? '',
    ext: '.mkv',
    resolution: '',
    source: '',
    video_codec: '',
    audio_codec: '',
    group: '',
  }
  return template.replace(/\{\{\s*([a-zA-Z_]+)\s*\}\}/g, (_match, key: string) => {
    return context[key] ?? ''
  })
}
