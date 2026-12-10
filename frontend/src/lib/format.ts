export type Tone =
  | 'neutral'
  | 'amber'
  | 'green'
  | 'red'
  | 'blue'
  | 'brown'
  | 'accent'

export interface StatusMeta {
  label: string
  tone: Tone
}

export const STATUS_META: Record<string, StatusMeta> = {
  discovered: { label: '已发现', tone: 'neutral' },
  parsed: { label: '已解析', tone: 'neutral' },
  matched: { label: '已匹配', tone: 'blue' },
  planned: { label: '待应用', tone: 'blue' },
  applied: { label: '已整理', tone: 'green' },
  needs_review: { label: '待审核', tone: 'amber' },
  rejected: { label: '无法识别', tone: 'red' },
  ignored: { label: '已忽略', tone: 'neutral' },
  failed: { label: '失败', tone: 'red' },
  missing: { label: '源缺失', tone: 'brown' },
  pending: { label: '待应用', tone: 'blue' },
  applying: { label: '应用中', tone: 'blue' },
  running: { label: '执行中', tone: 'blue' },
  skipped: { label: '已跳过', tone: 'neutral' },
  undoing: { label: '撤销中', tone: 'blue' },
  undone: { label: '已撤销', tone: 'neutral' },
  partially_applied: { label: '部分应用', tone: 'amber' },
  applied_cs: { label: '已应用', tone: 'green' },
  cancelled: { label: '已取消', tone: 'neutral' },
  queued: { label: '排队中', tone: 'neutral' },
  completed: { label: '已完成', tone: 'green' },
  interrupted: { label: '已中断', tone: 'amber' },
}

export function statusLabel(status: string): string {
  return STATUS_META[status]?.label ?? status
}

export function statusTone(status: string): Tone {
  return STATUS_META[status]?.tone ?? 'neutral'
}

export function confidenceClass(value: number | null): 'low' | 'mid' | 'high' {
  if (value === null || value < 60) return 'low'
  if (value < 90) return 'mid'
  return 'high'
}

export function confidenceLabel(value: number | null): string {
  if (value === null) return '—'
  if (value >= 90) return '可自动应用'
  if (value >= 60) return '需审核'
  return '疑似失败'
}

export function formatBytes(size: number | null): string {
  if (size === null || size === undefined || Number.isNaN(size)) return '—'
  if (size < 1024) return `${size} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let value = size / 1024
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${Math.round(value)} ${units[unit]}`
}

export function formatDateTime(
  iso: string | null,
  timeZone?: string,
): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    }).format(date)
  } catch {
    return iso
  }
}

export function formatRelativeCount(value: number): string {
  if (!Number.isFinite(value)) return '—'
  return value.toLocaleString('zh-CN')
}
