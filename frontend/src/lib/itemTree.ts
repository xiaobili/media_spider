import type { ItemDetailDTO, ItemSummaryDTO } from '@/api/types'

export interface ItemTree {
  seasons: ItemSummaryDTO[]
  episodes: ItemSummaryDTO[]
}

export function flattenItemTree(
  top: ItemDetailDTO,
  seasonDetails: ItemDetailDTO[] = [],
): ItemTree {
  if (top.kind === 'episode') {
    return { seasons: [], episodes: [top] }
  }
  if (top.kind !== 'tv') {
    return { seasons: [], episodes: [] }
  }

  const seasons = top.children
    .filter((child) => child.kind === 'season')
    .sort((left, right) => (left.season ?? 0) - (right.season ?? 0))
  const byId = new Map(seasonDetails.map((detail) => [detail.id, detail]))
  const episodes =
    seasons.length > 0
      ? seasons.flatMap((season) => {
          const detail = byId.get(season.id)
          return detail
            ? detail.children.filter((child) => child.kind === 'episode')
            : []
        })
      : top.children.filter((child) => child.kind === 'episode')

  episodes.sort(
    (left, right) =>
      (left.season ?? 0) - (right.season ?? 0) ||
      (left.episode_start ?? 0) - (right.episode_start ?? 0),
  )
  return { seasons, episodes }
}
