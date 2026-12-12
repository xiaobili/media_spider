import { apiRequest } from '@/api/client'
import type { HostMkdirResultDTO, PathBrowseDTO } from '@/api/types'

/**
 * Where the picker reads directories from:
 * - endpoint: a saved endpoint; paths are relative to its root path;
 * - draft: an endpoint being created; paths are relative to its base URL;
 * - host: absolute directories on the server host (local mount points).
 */
export type PathPickerSource =
  | { kind: 'endpoint'; endpointId: string }
  | {
      kind: 'draft'
      endpointKind: 'local' | 'openlist'
      baseUrl: string
      credentials?: Record<string, string> | null
    }
  | { kind: 'host' }

export const PATH_PAGE_SIZE = 200

export function browsePath(
  source: PathPickerSource,
  path: string,
  page = 1,
): Promise<PathBrowseDTO> {
  const query = { path, page, page_size: PATH_PAGE_SIZE }
  if (source.kind === 'endpoint') {
    return apiRequest<PathBrowseDTO>(
      `/api/endpoints/${encodeURIComponent(source.endpointId)}/browse`,
      { query },
    )
  }
  if (source.kind === 'draft') {
    return apiRequest<PathBrowseDTO>('/api/endpoints/browse', {
      method: 'POST',
      body: {
        kind: source.endpointKind,
        base_url: source.baseUrl,
        credentials: source.credentials ?? null,
        ...query,
      },
    })
  }
  return apiRequest<PathBrowseDTO>('/api/host/browse', { query })
}

export function createHostDirectory(path: string): Promise<HostMkdirResultDTO> {
  return apiRequest<HostMkdirResultDTO>('/api/host/mkdir', {
    method: 'POST',
    body: { path },
  })
}
