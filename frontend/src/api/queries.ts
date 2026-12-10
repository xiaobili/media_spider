import { useInfiniteQuery, useQuery } from '@tanstack/vue-query'
import { computed, toValue, type MaybeRefOrGetter } from 'vue'

import { apiRequest } from './client'
import { queryKeys } from './keys'
import type {
  ChangeSetDTO,
  ChangeSetSummaryDTO,
  EndpointDTO,
  ItemSummaryDTO,
  LibraryDTO,
  PageOf,
  SettingsDTO,
} from './types'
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
