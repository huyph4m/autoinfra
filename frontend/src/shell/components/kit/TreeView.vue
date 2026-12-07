<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { type TreeNodeData, flattenTree, treeKey } from './kitLogic'

const props = defineProps<{
  nodes: TreeNodeData[]
  label?: string
  selectedId?: string | null
  expandedIds?: string[]
}>()
const emit = defineEmits<{ select: [id: string]; 'update:expandedIds': [ids: string[]] }>()

const internal = ref<Set<string>>(new Set(props.expandedIds ?? []))
const focusId = ref<string | null>(null)
const root = ref<HTMLElement | null>(null)

const expanded = computed(() => (props.expandedIds ? new Set(props.expandedIds) : internal.value))
const rows = computed(() => flattenTree(props.nodes, expanded.value))
const tabbable = computed(() => {
  const ids = rows.value.map((r) => r.node.id)
  if (focusId.value && ids.includes(focusId.value)) return focusId.value
  if (props.selectedId && ids.includes(props.selectedId)) return props.selectedId
  return ids[0] ?? null
})

function setExpanded(next: Set<string>) {
  internal.value = next
  emit('update:expandedIds', [...next].sort())
}

async function focusRow(id: string | null) {
  focusId.value = id
  await nextTick()
  if (id) {
    const escaped = typeof CSS !== 'undefined' && typeof CSS.escape === 'function' ? CSS.escape(id) : id
    root.value?.querySelector<HTMLElement>(`[data-node-id="${escaped}"]`)?.focus()
  }
}

function onKey(e: KeyboardEvent, id: string) {
  const res = treeKey(e.key, rows.value, id, expanded.value)
  if (!['ArrowDown', 'ArrowUp', 'ArrowLeft', 'ArrowRight', 'Home', 'End', 'Enter', ' '].includes(e.key)) return
  e.preventDefault()
  if (res.expanded.size !== expanded.value.size || [...res.expanded].some((x) => !expanded.value.has(x))) {
    setExpanded(res.expanded)
  }
  if (res.activate) emit('select', id)
  if (res.focusId !== id) void focusRow(res.focusId)
}

function toggle(id: string, open: boolean | null) {
  if (open === null) return
  const next = new Set(expanded.value)
  if (open) next.delete(id)
  else next.add(id)
  setExpanded(next)
}
</script>

<template>
  <ul ref="root" class="cr-kit-tree" role="tree" :aria-label="label" data-testid="tree">
    <li
      v-for="row in rows"
      :key="row.node.id"
      role="treeitem"
      class="cr-kit-tree-row"
      :class="{ 'is-selected': row.node.id === selectedId }"
      :style="{ paddingInlineStart: `${(row.level - 1) * 18 + 6}px` }"
      :aria-level="row.level"
      :aria-posinset="row.posInSet"
      :aria-setsize="row.setSize"
      :aria-expanded="row.expanded === null ? undefined : row.expanded"
      :aria-selected="row.node.id === selectedId"
      :tabindex="row.node.id === tabbable ? 0 : -1"
      :data-node-id="row.node.id"
      :data-testid="`tree-node-${row.node.id}`"
      @keydown.self="onKey($event, row.node.id)"
      @focus.self="focusId = row.node.id"
      @click="
        () => {
          toggle(row.node.id, row.expanded)
          emit('select', row.node.id)
        }
      "
    >
      <span class="cr-kit-tree-twisty" aria-hidden="true">{{ row.expanded === null ? '' : row.expanded ? '▾' : '▸' }}</span>
      <span
        v-if="row.node.status"
        class="cr-kit-dot"
        :class="`is-${row.node.status}`"
        role="img"
        :aria-label="row.node.statusLabel ?? row.node.status"
        :data-status="row.node.status"
      />
      <span class="cr-kit-tree-label">{{ row.node.label }}</span>
    </li>
  </ul>
</template>
