import { useQuery } from '@tanstack/vue-query'

import { apiRequest } from './client'
import { queryKeys } from './keys'
import type { EndpointDTO, LibraryDTO, PageOf } from './types'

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
