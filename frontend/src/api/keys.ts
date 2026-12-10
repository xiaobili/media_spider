export const queryKeys = {
  health: ['health'] as const,
  me: ['me'] as const,
  libraries: ['libraries'] as const,
  library: (id: string) => ['library', id] as const,
  items: (libraryId: string, filters: Record<string, unknown>) =>
    ['items', libraryId, filters] as const,
  item: (id: string) => ['item', id] as const,
  itemTree: (id: string) => ['item-tree', id] as const,
  itemHistory: (id: string, page: number) => ['item-history', id, page] as const,
  runs: (filters: Record<string, unknown>) => ['runs', filters] as const,
  run: (id: string) => ['run', id] as const,
  changesets: (libraryId: string) => ['changesets', libraryId] as const,
  changeset: (id: string) => ['changeset', id] as const,
  settings: ['settings'] as const,
  endpoints: ['endpoints'] as const,
}
