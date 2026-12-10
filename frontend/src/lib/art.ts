const PALETTE: Array<[string, string]> = [
  ['#123c4a', '#d47a3a'],
  ['#3b1220', '#8e2f4a'],
  ['#26331b', '#c9b98a'],
  ['#201a3d', '#5b4b9e'],
  ['#3c1a12', '#b35a2e'],
  ['#1b2b38', '#6a93a8'],
  ['#2c1d12', '#c08a5a'],
  ['#101c2c', '#2f6f8f'],
  ['#2b1230', '#8a3d80'],
  ['#15251f', '#4f8f6a'],
  ['#2a2414', '#a88a3a'],
  ['#1a1a1a', '#6a6a6a'],
  ['#1f2d3a', '#d1a15a'],
  ['#2b1a1a', '#a14c4c'],
  ['#182a2a', '#4f9c9c'],
  ['#241d35', '#8b6cc1'],
]

export function artColors(id: string): [string, string] {
  let hash = 0
  for (let index = 0; index < id.length; index += 1) {
    hash = (hash * 31 + id.charCodeAt(index)) >>> 0
  }
  return PALETTE[hash % PALETTE.length] ?? PALETTE[0]
}

export function firstChar(value: string | null | undefined): string {
  return (value ?? '?').trim().slice(0, 1) || '?'
}
