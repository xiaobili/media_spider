export interface ApiErrorPayload {
  code?: string
  message?: string
  detail?: Record<string, unknown> | null
  request_id?: string
}

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly detail: Record<string, unknown> | null
  readonly requestId: string | null

  constructor(
    status: number,
    code: string,
    message: string,
    detail: Record<string, unknown> | null = null,
    requestId: string | null = null,
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.detail = detail
    this.requestId = requestId
  }
}

let csrfToken: string | null = null
let unauthorizedHandler: (() => void) | null = null
let csrfRefresher: (() => Promise<boolean>) | null = null

export function setCsrfToken(token: string | null): void {
  csrfToken = token
}

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler
}

export function setCsrfRefresher(refresher: (() => Promise<boolean>) | null): void {
  csrfRefresher = refresher
}

export interface ApiRequestOptions {
  method?: string
  body?: unknown
  query?: Record<string, unknown>
  signal?: AbortSignal
  headers?: Record<string, string>
}

function buildUrl(path: string, query?: Record<string, unknown>): string {
  if (!query) return path
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === '') continue
    if (Array.isArray(value)) {
      for (const entry of value) {
        if (entry !== undefined && entry !== null && entry !== '') {
          params.append(key, String(entry))
        }
      }
    } else {
      params.append(key, String(value))
    }
  }
  const suffix = params.toString()
  return suffix ? `${path}?${suffix}` : path
}

async function errorFrom(response: Response): Promise<ApiError> {
  let payload: ApiErrorPayload | null = null
  try {
    payload = (await response.json()) as ApiErrorPayload
  } catch {
    payload = null
  }
  return new ApiError(
    response.status,
    payload?.code ?? 'HTTP_ERROR',
    payload?.message ?? response.statusText,
    payload?.detail ?? null,
    payload?.request_id ?? null,
  )
}

export async function apiRequest<T>(
  path: string,
  options: ApiRequestOptions = {},
): Promise<T> {
  const url = buildUrl(path, options.query)
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const method = (options.method ?? 'GET').toUpperCase()
    const headers: Record<string, string> = { ...(options.headers ?? {}) }
    if (method !== 'GET' && method !== 'HEAD' && csrfToken) {
      headers['X-CSRF-Token'] = csrfToken
    }
    let body: string | undefined
    if (options.body !== undefined) {
      headers['Content-Type'] = 'application/json'
      body = JSON.stringify(options.body)
    }
    const response = await fetch(url, {
      method,
      headers,
      body,
      credentials: 'same-origin',
      signal: options.signal,
    })
    if (!response.ok) {
      const error = await errorFrom(response)
      if (response.status === 401) {
        unauthorizedHandler?.()
      }
      if (
        attempt === 0 &&
        response.status === 403 &&
        error.code === 'CSRF_INVALID' &&
        csrfRefresher
      ) {
        const refreshed = await csrfRefresher()
        if (refreshed) continue
      }
      throw error
    }
    if (response.status === 204) return undefined as T
    const text = await response.text()
    return (text ? JSON.parse(text) : undefined) as T
  }
  throw new ApiError(403, 'CSRF_INVALID', 'CSRF 校验失败')
}
