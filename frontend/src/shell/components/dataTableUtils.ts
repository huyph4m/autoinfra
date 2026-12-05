export interface DataTableColumn<T = Record<string, unknown>> {
  key: string
  label: string
  sortable?: boolean
  align?: 'left' | 'center' | 'right'
  width?: string
  accessor?: (row: T) => unknown
}

export interface TableQueryState {
  q: string
  sort: string
  limit: number
  offset: number
}

export function parseSortToken(sort?: string): { key: string; direction: 'asc' | 'desc' } | null {
  if (!sort || !sort.trim()) return null
  const trimmed = sort.trim()
  if (trimmed.startsWith('-')) {
    const key = trimmed.slice(1)
    return key ? { key, direction: 'desc' } : null
  }
  return { key: trimmed, direction: 'asc' }
}

export function nextSortToken(currentSort: string | undefined, columnKey: string): string {
  const parsed = parseSortToken(currentSort)
  if (!parsed || parsed.key !== columnKey) return columnKey
  if (parsed.direction === 'asc') return `-${columnKey}`
  return columnKey
}

export function ariaSortFor(
  currentSort: string | undefined,
  columnKey: string,
  sortable?: boolean,
): 'ascending' | 'descending' | 'none' | undefined {
  if (!sortable) return undefined
  const parsed = parseSortToken(currentSort)
  if (!parsed || parsed.key !== columnKey) return 'none'
  return parsed.direction === 'asc' ? 'ascending' : 'descending'
}

export function readCellValue<T>(row: T, col: DataTableColumn<T>): unknown {
  if (col.accessor) return col.accessor(row)
  if (row && typeof row === 'object' && col.key in (row as Record<string, unknown>)) {
    return (row as Record<string, unknown>)[col.key]
  }
  return undefined
}

export function applyClientTableOps<T>(
  rows: readonly T[],
  columns: readonly DataTableColumn<T>[],
  query: TableQueryState,
): { items: T[]; total: number } {
  const needle = query.q.trim().toLowerCase()
  let filtered = [...rows]

  if (needle) {
    filtered = filtered.filter((row) =>
      columns.some((col) => {
        const val = readCellValue(row, col)
        return val !== null && val !== undefined && String(val).toLowerCase().includes(needle)
      }),
    )
  }

  const parsedSort = parseSortToken(query.sort)
  if (parsedSort) {
    const col = columns.find((c) => c.key === parsedSort.key)
    const sign = parsedSort.direction === 'desc' ? -1 : 1
    filtered.sort((a, b) => {
      const va = col ? readCellValue(a, col) : (a as Record<string, unknown>)?.[parsedSort.key]
      const vb = col ? readCellValue(b, col) : (b as Record<string, unknown>)?.[parsedSort.key]
      if (va === vb) return 0
      if (va === null || va === undefined) return 1
      if (vb === null || vb === undefined) return -1
      if (typeof va === 'number' && typeof vb === 'number') return (va - vb) * sign
      return String(va).localeCompare(String(vb)) * sign
    })
  }

  const total = filtered.length
  const safeLimit = Math.max(1, query.limit)
  const safeOffset = Math.max(0, query.offset)
  return {
    items: filtered.slice(safeOffset, safeOffset + safeLimit),
    total,
  }
}
