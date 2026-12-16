import { describe, expect, it } from 'vitest'

import {
  confidenceClass,
  confidenceLabel,
  formatBytes,
  formatDateTime,
  statusLabel,
} from './format'

describe('format', () => {
  it('maps confidence bands', () => {
    expect(confidenceClass(null)).toBe('low')
    expect(confidenceClass(59)).toBe('low')
    expect(confidenceClass(60)).toBe('mid')
    expect(confidenceClass(89)).toBe('mid')
    expect(confidenceClass(90)).toBe('high')
  })

  it('labels confidence', () => {
    expect(confidenceLabel(95)).toBe('可自动应用')
    expect(confidenceLabel(70)).toBe('需审核')
    expect(confidenceLabel(40)).toBe('疑似失败')
  })

  it('formats bytes', () => {
    expect(formatBytes(null)).toBe('—')
    expect(formatBytes(820 * 1024)).toBe('820 KB')
    expect(formatBytes(3 * 1024 * 1024)).toBe('3 MB')
  })

  it('formats dates and values', () => {
    expect(formatDateTime(null)).toBe('—')
    expect(formatDateTime('not-a-date')).toBe('not-a-date')
    expect(statusLabel('needs_review')).toBe('待审核')
    expect(statusLabel('undone')).toBe('已撤销')
  })
})
