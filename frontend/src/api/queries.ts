import { useInfiniteQuery, useQuery } from '@tanstack/vue-query'
import { computed, toValue, type MaybeRefOrGetter } from 'vue'

import { apiRequest } from './client'
import { queryKeys } from './keys'
import type {
  ChangeSetDTO,
  ChangeSetSummaryDTO,
  EndpointDTO,
  HealthDTO,
  ItemDetailDTO,
  ItemHistoryDTO,
  ItemSummaryDTO,
  LibraryDTO,
  PageOf,
  RunDTO,
  SettingsDTO,
} from './types'
import { flattenItemTree } from '@/lib/itemTree'
import type { LibraryFilters } from '@/lib/library'

export function useLibrariesQuery() {
  return useQuery({
    queryKey: queryKeys.libraries,
    queryFn: () => apiRequest<PageOf<LibraryDTO>>('/api/libraries'),
  })
}

export function useEndpointsQuery() {
  return useQuery({
    queryKey: queryKeys.endpoints,
    queryFn: () => apiRequest<PageOf<EndpointDTO>>('/api/endpoints'),
  })
}

export function useSettingsQuery() {
  return useQuery({
    queryKey: queryKeys.settings,
    queryFn: () => apiRequest<SettingsDTO>('/api/settings'),
  })
}

export function useLibraryQuery(libraryId: MaybeRefOrGetter<string>) {
  return useQuery({
    queryKey: computed(() => queryKeys.library(toValue(libraryId))),
    queryFn: () =>
      apiRequest<LibraryDTO>(`/api/libraries/${toValue(libraryId)}`),
    enabled: computed(() => Boolean(toValue(libraryId))),
  })
}

function sortParam(sort: LibraryFilters['sort']): string {
  if (sort === 'title') return 'title_asc'
  if (sort === 'confidence') return 'confidence_asc'
  return 'updated_desc'
}

export function useLibraryItemsQuery(
  libraryId: MaybeRefOrGetter<string>,
  filters: MaybeRefOrGetter<LibraryFilters & { pageSize?: number }>,
) {
  return useInfiniteQuery({
    queryKey: computed(() => [
      'items',
      toValue(libraryId),
      toValue(filters),
    ]),
    initialPageParam: 1,
    queryFn: ({ pageParam }) => {
      const value = toValue(filters)
      const query: Record<string, unknown> = {
        library_id: toValue(libraryId),
        page: pageParam,
        page_size: value.pageSize ?? 60,
        sort: sortParam(value.sort),
      }
      if (value.filter !== 'all') query.status = [value.filter]
      if (value.q.trim()) query.q = value.q.trim()
      return apiRequest<PageOf<ItemSummaryDTO>>('/api/items', { query })
    },
    getNextPageParam: (lastPage) =>
      lastPage.page * lastPage.page_size < lastPage.total
        ? lastPage.page + 1
        : undefined,
    enabled: computed(() => Boolean(toValue(libraryId))),
  })
}

export function useChangesetsQuery(
  libraryId: MaybeRefOrGetter<string>,
  pageSize = 50,
) {
  return useQuery({
    queryKey: computed(() => queryKeys.changesets(toValue(libraryId))),
    queryFn: () =>
      apiRequest<PageOf<ChangeSetSummaryDTO>>('/api/changesets', {
        query: {
          library_id: toValue(libraryId),
          page_size: pageSize,
        },
      }),
    enabled: computed(() => Boolean(toValue(libraryId))),
  })
}

export function useChangesetQuery(changesetId: MaybeRefOrGetter<string | null>) {
  return useQuery({
    queryKey: computed(() => queryKeys.changeset(toValue(changesetId) ?? '')),
    queryFn: () =>
      apiRequest<ChangeSetDTO>(
        `/api/changesets/${toValue(changesetId) ?? ''}`,
      ),
    enabled: computed(() => Boolean(toValue(changesetId))),
  })
}

export function useItemQuery(itemId: MaybeRefOrGetter<string>) {
  return useQuery({
    queryKey: computed(() => queryKeys.item(toValue(itemId))),
    queryFn: () =>
      apiRequest<ItemDetailDTO>(`/api/items/${toValue(itemId)}`),
    enabled: computed(() => Boolean(toValue(itemId))),
  })
}

export function useItemTreeQuery(itemId: MaybeRefOrGetter<string>) {
  return useQuery({
    queryKey: computed(() => queryKeys.itemTree(toValue(itemId))),
    queryFn: async () => {
      const top = await apiRequest<ItemDetailDTO>(
        `/api/items/${toValue(itemId)}`,
      )
      const seasonChildren = top.children.filter(
        (child) => child.kind === 'season',
      )
      const seasonDetails = await Promise.all(
        seasonChildren.map((season) =>
          apiRequest<ItemDetailDTO>(`/api/items/${season.id}`),
        ),
      )
      return flattenItemTree(top, seasonDetails)
    },
    enabled: computed(() => Boolean(toValue(itemId))),
  })
}

export function useItemHistoryQuery(
  itemId: MaybeRefOrGetter<string>,
  page = 1,
) {
  return useQuery({
    queryKey: computed(() => queryKeys.itemHistory(toValue(itemId), page)),
    queryFn: () =>
      apiRequest<ItemHistoryDTO>(`/api/items/${toValue(itemId)}/history`, {
        query: { page, page_size: 20 },
      }),
    enabled: computed(() => Boolean(toValue(itemId))),
  })
}

export function useRunsQuery(filters: MaybeRefOrGetter<Record<string, unknown>> = {}) {
  return useQuery({
    queryKey: computed(() => queryKeys.runs(toValue(filters))),
    queryFn: () =>
      apiRequest<PageOf<RunDTO>>('/api/runs', {
        query: { page_size: 20, ...toValue(filters) },
      }),
  })
}

export function useRunQuery(runId: MaybeRefOrGetter<string | null>) {
  return useQuery({
    queryKey: computed(() => queryKeys.run(toValue(runId) ?? '')),
    queryFn: () => apiRequest<RunDTO>(`/api/runs/${toValue(runId) ?? ''}`),
    enabled: computed(() => Boolean(toValue(runId))),
  })
}

export function useHealthQuery() {
  return useQuery({
    queryKey: queryKeys.health,
    queryFn: () => apiRequest<HealthDTO>('/api/health'),
    staleTime: 30_000,
  })
}
