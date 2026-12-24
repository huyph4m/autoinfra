<script setup lang="ts" generic="T extends Record<string, any>">
import { computed, useId } from 'vue'
import { ApiError } from '../api/client'
import { t } from '../i18n/strings'
import EmptyState from './EmptyState.vue'
import ErrorBanner from './ErrorBanner.vue'
import LoadingState from './LoadingState.vue'
import ShellIcon from './ShellIcon.vue'
import {
  type DataTableColumn,
  type TableQueryState,
  applyClientTableOps,
  ariaSortFor,
  nextSortToken,
  parseSortToken,
  readCellValue,
} from './dataTableUtils'

const props = withDefaults(
  defineProps<{
    columns: readonly DataTableColumn<T>[]
    items: readonly T[]
    total?: number
    limit?: number
    offset?: number
    sort?: string
    search?: string
    searchable?: boolean
    searchPlaceholder?: string
    clientSide?: boolean
    loading?: boolean
    error?: ApiError | { code?: string; message?: string } | Error | null
    rowKey?: string | ((row: T, index: number) => string)
    clickableRows?: boolean
    emptyTitle?: string
    emptyDescription?: string
    caption?: string
    pageSizeOptions?: readonly number[]
    /** Row key of the selected row (inspector binding); highlights it with the selected surface. */
    selectedKey?: string
  }>(),
  {
    total: undefined,
    limit: 25,
    offset: 0,
    sort: '',
    search: '',
    searchable: true,
    searchPlaceholder: undefined,
    clientSide: false,
    loading: false,
    error: null,
    rowKey: 'id',
    clickableRows: false,
    emptyTitle: undefined,
    emptyDescription: undefined,
    caption: 'Workspace records table',
    pageSizeOptions: () => [10, 25, 50, 100],
    selectedKey: undefined,
  },
)

const emit = defineEmits<{
  'update:search': [q: string]
  'update:sort': [sort: string]
  'update:offset': [offset: number]
  'update:limit': [limit: number]
  'query-change': [query: TableQueryState]
  'row-click': [row: T]
  retry: []
}>()

const searchInputId = `cr-table-search-${useId()}`
const pageSizeId = `cr-table-pagesize-${useId()}`

const clientProcessed = computed(() => {
  if (!props.clientSide) return null
  return applyClientTableOps(props.items, props.columns, {
    q: props.search,
    sort: props.sort,
    limit: props.limit,
    offset: props.offset,
  })
})

const displayedItems = computed<readonly T[]>(() =>
  clientProcessed.value ? clientProcessed.value.items : props.items,
)

const resolvedTotal = computed<number>(() => {
  if (clientProcessed.value) return clientProcessed.value.total
  return props.total ?? props.items.length
})

const showingRange = computed(() => {
  if (resolvedTotal.value === 0 || displayedItems.value.length === 0) {
    return t('table.zeroShowing')
  }
  const from = Math.min(resolvedTotal.value, props.offset + 1)
  const to = Math.min(resolvedTotal.value, props.offset + displayedItems.value.length)
  return t('table.showing', { from, to, total: resolvedTotal.value })
})

const hasPrev = computed(() => props.offset > 0)
const hasNext = computed(() => props.offset + props.limit < resolvedTotal.value)

function emitQuery(next: Partial<TableQueryState>) {
  const merged: TableQueryState = {
    q: next.q ?? props.search,
    sort: next.sort ?? props.sort,
    limit: next.limit ?? props.limit,
    offset: next.offset ?? props.offset,
  }
  emit('query-change', merged)
}

function onSearchInput(event: Event) {
  const q = (event.target as HTMLInputElement).value
  emit('update:search', q)
  emit('update:offset', 0)
  emitQuery({ q, offset: 0 })
}

function onToggleSort(col: DataTableColumn<T>) {
  if (!col.sortable) return
  const sort = nextSortToken(props.sort, col.key)
  emit('update:sort', sort)
  emit('update:offset', 0)
  emitQuery({ sort, offset: 0 })
}

function onPageSizeChange(event: Event) {
  const limit = Number((event.target as HTMLSelectElement).value) || 25
  emit('update:limit', limit)
  emit('update:offset', 0)
  emitQuery({ limit, offset: 0 })
}

function onPrevPage() {
  if (!hasPrev.value) return
  const offset = Math.max(0, props.offset - props.limit)
  emit('update:offset', offset)
  emitQuery({ offset })
}

function onNextPage() {
  if (!hasNext.value) return
  const offset = props.offset + props.limit
  emit('update:offset', offset)
  emitQuery({ offset })
}

function resolveKey(row: T, index: number): string {
  if (typeof props.rowKey === 'function') return props.rowKey(row, index)
  const v = row?.[props.rowKey]
  return v !== undefined && v !== null ? String(v) : String(index)
}

// DataTable v2 (UX-020): clickable rows are focusable and open with Enter or Space.
function onRowKeydown(event: KeyboardEvent, row: T) {
  if (!props.clickableRows || event.target !== event.currentTarget) return
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault()
    emit('row-click', row)
  }
}

function sortIconFor(key: string): string {
  const parsed = parseSortToken(props.sort)
  if (!parsed || parsed.key !== key) return 'sort'
  return parsed.direction === 'asc' ? 'sort-asc' : 'sort-desc'
}
</script>

<template>
  <div class="cr-table-card" data-testid="data-table">
    <div
      v-if="props.searchable || $slots.filters || $slots['toolbar-actions']"
      class="cr-table-toolbar"
    >
      <div v-if="props.searchable" class="cr-table-search">
        <span class="cr-table-search-icon" aria-hidden="true">
          <ShellIcon name="search" :size="15" />
        </span>
        <input
          :id="searchInputId"
          type="search"
          :value="props.search"
          :placeholder="props.searchPlaceholder ?? t('table.searchPlaceholder')"
          :aria-label="t('table.searchLabel')"
          data-testid="data-table-search"
          @input="onSearchInput"
        />
      </div>

      <div v-if="$slots.filters" class="cr-cluster">
        <slot name="filters" />
      </div>

      <div v-if="$slots['toolbar-actions']" class="cr-cluster" style="margin-left: auto">
        <slot name="toolbar-actions" />
      </div>
    </div>

    <div v-if="props.error" style="padding: 12px 16px">
      <ErrorBanner :error="props.error" retryable @retry="emit('retry')" />
    </div>

    <LoadingState v-if="props.loading && displayedItems.length === 0" />

    <template v-else-if="displayedItems.length === 0">
      <slot name="empty">
        <EmptyState
          :title="props.emptyTitle ?? t('table.emptyTitle')"
          :description="props.emptyDescription ?? t('table.emptyDescription')"
        />
      </slot>
    </template>

    <div v-else class="cr-table-scroll">
      <table class="cr-table">
        <caption>{{ props.caption }}</caption>
        <thead>
          <tr>
            <th
              v-for="col in props.columns"
              :key="col.key"
              scope="col"
              :aria-sort="ariaSortFor(props.sort, col.key, col.sortable)"
              :style="{
                width: col.width,
                textAlign: col.align ?? 'left',
              }"
            >
              <button
                v-if="col.sortable"
                type="button"
                class="cr-sort-btn"
                :data-testid="`sort-${col.key}`"
                @click="onToggleSort(col)"
              >
                <span>{{ col.label }}</span>
                <ShellIcon :name="sortIconFor(col.key)" :size="13" />
              </button>
              <span v-else>{{ col.label }}</span>
            </th>
            <th v-if="$slots['row-actions']" scope="col" class="cr-col-actions">
              Actions
            </th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="(row, idx) in displayedItems"
            :key="resolveKey(row, idx)"
            :class="{ clickable: props.clickableRows, 'is-selected': props.selectedKey !== undefined && resolveKey(row, idx) === props.selectedKey }"
            :tabindex="props.clickableRows ? 0 : undefined"
            data-testid="data-table-row"
            @click="props.clickableRows ? emit('row-click', row) : undefined"
            @keydown="onRowKeydown($event, row)"
          >
            <td
              v-for="col in props.columns"
              :key="col.key"
              :style="{ textAlign: col.align ?? 'left' }"
            >
              <slot :name="`cell-${col.key}`" :row="row" :value="readCellValue(row, col)">
                {{ readCellValue(row, col) ?? '—' }}
              </slot>
            </td>
            <td v-if="$slots['row-actions']" class="cr-col-actions" @click.stop @keydown.stop>
              <slot name="row-actions" :row="row" />
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="cr-table-footer" data-testid="data-table-footer">
      <span data-testid="data-table-summary">{{ showingRange }}</span>
      <div class="cr-pagination-controls">
        <label :for="pageSizeId">
          <span>{{ t('table.pageSize') }}</span>
          <select
            :id="pageSizeId"
            :value="props.limit"
            data-testid="data-table-limit"
            @change="onPageSizeChange"
          >
            <option v-for="opt in props.pageSizeOptions" :key="opt" :value="opt">
              {{ opt }}
            </option>
          </select>
        </label>
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          :disabled="!hasPrev"
          data-testid="data-table-prev"
          @click="onPrevPage"
        >
          <ShellIcon name="chevron-left" :size="14" />
          {{ t('table.previousPage') }}
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          :disabled="!hasNext"
          data-testid="data-table-next"
          @click="onNextPage"
        >
          {{ t('table.nextPage') }}
          <ShellIcon name="chevron-right" :size="14" />
        </button>
      </div>
    </div>
  </div>
</template>
