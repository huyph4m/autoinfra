<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import type { DefinitionPaletteEntry } from '../model/types'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
const query = ref('')
const input = ref<HTMLInputElement | null>(null)
const listWrap = ref<HTMLElement | null>(null)

const TITLES: Record<string, string> = {
  access: 'Access',
  compute: 'Compute',
  endpoints: 'Endpoints',
  evidence: 'Evidence',
  external: 'External',
  network: 'Network',
  security: 'Security',
  security_controls: 'Security controls',
  targets: 'Targets',
  traffic_emulation: 'Traffic and emulation',
}

function matchesQuery(p: DefinitionPaletteEntry, rawQuery: string): boolean {
  if (!rawQuery) return true
  const terms = rawQuery
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
  const haystack = [
    p.definition_id,
    p.display_name,
    p.category,
    p.kind,
    p.description,
    ...(p.keywords ?? []),
  ]
    .join(' ')
    .toLowerCase()
  return terms.every((term) => haystack.includes(term))
}

const groups = computed(() => {
  const q = query.value.trim()
  const hits = d.palette.filter((p) => matchesQuery(p, q))
  const by = new Map<string, DefinitionPaletteEntry[]>()
  for (const p of hits) {
    by.set(p.category, [...(by.get(p.category) ?? []), p])
  }
  return [...by.entries()]
    .sort(([a], [b]) => (TITLES[a] ?? a).localeCompare(TITLES[b] ?? b))
    .map(([cat, items]) => ({
      cat,
      title: TITLES[cat] ?? cat.replace(/_/g, ' '),
      items,
    }))
})

function add(p: DefinitionPaletteEntry) {
  d.addDefinition(p)
}

function drag(e: DragEvent, p: DefinitionPaletteEntry) {
  e.dataTransfer?.setData('application/x-range-definition', p.definition_id)
  e.dataTransfer?.setData('application/x-range-component', p.definition_id)
  if (e.dataTransfer) e.dataTransfer.effectAllowed = 'copy'
}

function enterAdds() {
  const first = groups.value.flatMap((g) => g.items)[0]
  if (first) add(first)
}

function focusFirstItem() {
  const firstBtn = listWrap.value?.querySelector<HTMLButtonElement>('button.creator-item')
  firstBtn?.focus()
}

function onItemArrow(e: KeyboardEvent, dir: 1 | -1) {
  const buttons = Array.from(
    listWrap.value?.querySelectorAll<HTMLButtonElement>('button.creator-item') ?? [],
  )
  const idx = buttons.indexOf(e.currentTarget as HTMLButtonElement)
  if (idx === -1) return
  if (dir === -1 && idx === 0) {
    input.value?.focus()
    return
  }
  const next = buttons[idx + dir]
  next?.focus()
}

onMounted(() => nextTick(() => input.value?.focus()))
</script>

<template>
  <aside class="side-panel creator" data-testid="node-creator" aria-label="Node definitions palette">
    <header>
      <h2>
        {{
          d.pendingConnect
            ? `Connect to ${d.pendingConnect.node}:${d.pendingConnect.port}`
            : 'Add a node'
        }}
      </h2>
      <button
        type="button"
        class="icon-btn"
        title="Close (Esc)"
        aria-label="Close node creator"
        @click="d.closePanel()"
      >
        <Icon name="close" />
      </button>
    </header>
    <div class="search">
      <Icon name="search" :size="16" />
      <input
        ref="input"
        v-model="query"
        type="search"
        aria-label="Search node definitions"
        placeholder="Search node definitions…"
        data-testid="creator-search"
        @keydown.enter.prevent="enterAdds"
        @keydown.down.prevent="focusFirstItem"
      />
    </div>
    <div ref="listWrap" class="scroll">
      <p v-if="d.paletteError" class="err" role="alert">
        Could not load node definitions: {{ d.paletteError }}
      </p>
      <p v-else-if="groups.length === 0" class="muted">
        No node definition matches “{{ query }}”.
      </p>
      <section v-for="g in groups" :key="g.cat" :data-testid="`creator-category-${g.cat}`">
        <h3>{{ g.title }}</h3>
        <button
          v-for="p in g.items"
          :key="p.id"
          type="button"
          class="creator-item"
          draggable="true"
          :title="`${p.display_name} (${p.definition_id}@${p.version}) — ${p.description}`"
          :data-testid="`creator-item-${p.definition_id}`"
          @click="add(p)"
          @dragstart="drag($event, p)"
          @keydown.down.prevent="onItemArrow($event, 1)"
          @keydown.up.prevent="onItemArrow($event, -1)"
        >
          <span class="icon"><Icon :name="p.kind" :size="20" /></span>
          <span class="text">
            <span class="name">{{ p.display_name }}</span>
            <span class="desc">{{ p.description }}</span>
          </span>
          <span class="tag" :title="`Pinned version ${p.version}`">
            {{ p.scope === 'tenant' ? `custom · v${p.version}` : `v${p.version}` }}
          </span>
        </button>
      </section>
    </div>
  </aside>
</template>
