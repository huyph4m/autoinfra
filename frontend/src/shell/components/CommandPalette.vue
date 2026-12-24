<script setup lang="ts">
import { computed, nextTick, ref, useId, watch } from 'vue'
import { useRouter } from 'vue-router'
import { type ListResponse, apiClient } from '../api/client'
import { useAuth } from '../auth/store'
import { canTeleport, useOverlay } from '../composables/overlay'
import { useTheme } from '../composables/theme'
import { readRecent } from '../navigation/recent'
import type { RailGroup } from '../navigation/rail'
import { RAIL_GROUP_LABELS } from '../navigation/rail'
import Icon from './Icon.vue'

/**
 * Command palette v1 (S-06, D-28): jump to any permitted destination, recent pages, objects
 * found through list endpoints' `q`, and a few actions. Dialog + combobox/listbox pattern.
 */
const props = defineProps<{ open: boolean; rail: readonly RailGroup[] }>()
const emit = defineEmits<{ close: []; 'change-password': [] }>()

const router = useRouter()
const auth = useAuth()
const { theme, toggleTheme } = useTheme()

interface PaletteOption {
  key: string
  group: string
  label: string
  sub?: string
  icon: string
  run: () => void | Promise<unknown>
}

const query = ref('')
const activeIndex = ref(0)
const remote = ref<PaletteOption[]>([])
const searching = ref(false)
const dialogEl = ref<HTMLElement | null>(null)
const inputEl = ref<HTMLInputElement | null>(null)
const listId = `cr-palette-list-${useId()}`
const titleId = `cr-palette-title-${useId()}`

useOverlay({
  open: () => props.open,
  element: dialogEl,
  onClose: () => emit('close'),
  initialFocus: () => inputEl.value,
})

function go(to: string) {
  emit('close')
  void router.push(to)
}

const destinations = computed<PaletteOption[]>(() =>
  props.rail.flatMap((group) =>
    group.items.map((item) => ({
      key: `go:${item.id}`,
      group: 'Go to',
      label: item.label,
      sub: RAIL_GROUP_LABELS[group.id] || undefined,
      icon: item.icon,
      run: () => go(item.to),
    })),
  ),
)

const recent = computed<PaletteOption[]>(() =>
  readRecent().map((entry) => ({
    key: `recent:${entry.path}`,
    group: 'Recent',
    label: entry.title,
    sub: entry.path,
    icon: 'history',
    run: () => go(entry.path),
  })),
)

const actions = computed<PaletteOption[]>(() => {
  const list: PaletteOption[] = [
    {
      key: 'action:theme',
      group: 'Actions',
      label: theme.value === 'light' ? 'Switch to dark theme' : 'Switch to light theme',
      icon: theme.value === 'light' ? 'moon' : 'sun',
      run: () => {
        toggleTheme()
        emit('close')
      },
    },
    {
      key: 'action:password',
      group: 'Actions',
      label: 'Change password',
      icon: 'key',
      run: () => {
        emit('close')
        emit('change-password')
      },
    },
  ]
  if (auth.hasPermission('topology.view')) {
    list.unshift({ key: 'action:designer', group: 'Actions', label: 'Open the designer', icon: 'designer', run: () => go('/designer') })
  }
  if (auth.hasPermission('range.view')) {
    list.unshift({ key: 'action:ranges', group: 'Actions', label: 'View ranges', icon: 'ranges', run: () => go('/instances') })
  }
  return list
})

function matches(option: PaletteOption, needle: string): boolean {
  if (!needle) return true
  return `${option.label} ${option.sub ?? ''}`.toLowerCase().includes(needle)
}

const options = computed<PaletteOption[]>(() => {
  const needle = query.value.trim().toLowerCase()
  const local = [
    ...destinations.value.filter((o) => matches(o, needle)),
    ...(needle ? [] : recent.value),
    ...actions.value.filter((o) => matches(o, needle)),
  ]
  return [...local, ...remote.value]
})

const grouped = computed(() => {
  const out: { group: string; items: { option: PaletteOption; index: number }[] }[] = []
  options.value.forEach((option, index) => {
    let bucket = out.find((g) => g.group === option.group)
    if (!bucket) {
      bucket = { group: option.group, items: [] }
      out.push(bucket)
    }
    bucket.items.push({ option, index })
  })
  return out
})

let searchTimer: ReturnType<typeof setTimeout> | null = null
let searchSeq = 0

async function searchObjects(needle: string) {
  const seq = ++searchSeq
  const found: PaletteOption[] = []
  const lookups: Promise<void>[] = []
  if (auth.hasPermission('topology.view')) {
    lookups.push(
      apiClient
        .get<ListResponse<{ id: string; title: string; status: string }>>('/scenarios', { q: needle, limit: 5 }, { skipAuthRedirect: true })
        .then((res) => {
          for (const row of res.items ?? []) {
            found.push({ key: `scn:${row.id}`, group: 'Scenarios', label: row.title, sub: row.id, icon: 'scenarios', run: () => go(`/scenarios/${encodeURIComponent(row.id)}`) })
          }
        })
        .catch(() => undefined),
    )
  }
  if (auth.hasPermission('range.view')) {
    lookups.push(
      apiClient
        .get<ListResponse<{ id: string; name: string; state: string }>>('/instances', { q: needle, limit: 5 }, { skipAuthRedirect: true })
        .then((res) => {
          for (const row of res.items ?? []) {
            found.push({ key: `ins:${row.id}`, group: 'Ranges', label: row.name || row.id, sub: row.id, icon: 'ranges', run: () => go(`/instances/${encodeURIComponent(row.id)}`) })
          }
        })
        .catch(() => undefined),
    )
  }
  await Promise.all(lookups)
  if (seq === searchSeq) {
    remote.value = found
    searching.value = false
  }
}

watch(query, (value) => {
  activeIndex.value = 0
  remote.value = []
  if (searchTimer) clearTimeout(searchTimer)
  const needle = value.trim()
  if (needle.length < 2) {
    searching.value = false
    return
  }
  searching.value = true
  searchTimer = setTimeout(() => void searchObjects(needle), 200)
})

watch(
  () => props.open,
  async (isOpen) => {
    if (!isOpen) return
    query.value = ''
    remote.value = []
    activeIndex.value = 0
    await nextTick()
  },
)

function optionId(index: number) {
  return `${listId}-opt-${index}`
}

function onKeydown(event: KeyboardEvent) {
  const count = options.value.length
  if (event.key === 'ArrowDown') {
    event.preventDefault()
    if (count) activeIndex.value = (activeIndex.value + 1) % count
  } else if (event.key === 'ArrowUp') {
    event.preventDefault()
    if (count) activeIndex.value = (activeIndex.value - 1 + count) % count
  } else if (event.key === 'Enter') {
    event.preventDefault()
    void options.value[activeIndex.value]?.run()
  } else {
    return
  }
  void nextTick(() => {
    document.getElementById(optionId(activeIndex.value))?.scrollIntoView({ block: 'nearest' })
  })
}
</script>

<template>
  <Teleport to="body" :disabled="!canTeleport">
    <div v-if="props.open" class="cr-palette-backdrop cr-overlay-root" @click.self="emit('close')">
      <div
        ref="dialogEl"
        class="cr-palette"
        role="dialog"
        aria-modal="true"
        :aria-labelledby="titleId"
        data-testid="command-palette"
        tabindex="-1"
      >
        <h2 :id="titleId" class="cr-sr-only">Search or jump to</h2>
        <div class="cr-palette-input-row">
          <Icon name="search" :size="16" />
          <input
            ref="inputEl"
            v-model="query"
            class="cr-palette-input"
            type="text"
            role="combobox"
            aria-autocomplete="list"
            :aria-expanded="options.length > 0"
            :aria-controls="options.length ? listId : undefined"
            :aria-activedescendant="options.length ? optionId(activeIndex) : undefined"
            aria-label="Search destinations, ranges, scenarios and actions"
            placeholder="Search or jump to…"
            autocomplete="off"
            spellcheck="false"
            data-testid="command-palette-input"
            @keydown="onKeydown"
          />
          <kbd class="cr-kbd">Esc</kbd>
        </div>
        <div v-if="options.length" :id="listId" class="cr-palette-list" role="listbox" aria-label="Results">
          <div
            v-for="(bucket, bucketIndex) in grouped"
            :key="bucket.group"
            role="group"
            :aria-labelledby="`${listId}-g-${bucketIndex}`"
          >
            <div :id="`${listId}-g-${bucketIndex}`" class="cr-palette-group" role="presentation">{{ bucket.group }}</div>
            <div
              v-for="entry in bucket.items"
              :id="optionId(entry.index)"
              :key="entry.option.key"
              class="cr-palette-option"
              role="option"
              :aria-selected="entry.index === activeIndex"
              :data-testid="`command-option-${entry.option.key}`"
              @mousemove="activeIndex = entry.index"
              @click="entry.option.run()"
            >
              <Icon :name="entry.option.icon" :size="16" />
              <span>{{ entry.option.label }}</span>
              <span v-if="entry.option.sub" class="cr-palette-option-sub">{{ entry.option.sub }}</span>
            </div>
          </div>
        </div>
        <p class="cr-palette-status" role="status">
          <template v-if="searching">Searching…</template>
          <template v-else-if="options.length === 0">No matches. Try a range, scenario or page name.</template>
        </p>
        <div class="cr-palette-foot" aria-hidden="true">
          <span><kbd class="cr-kbd">↑</kbd> <kbd class="cr-kbd">↓</kbd> to move</span>
          <span><kbd class="cr-kbd">Enter</kbd> to open</span>
          <span><kbd class="cr-kbd">Esc</kbd> to close</span>
        </div>
      </div>
    </div>
  </Teleport>
</template>
