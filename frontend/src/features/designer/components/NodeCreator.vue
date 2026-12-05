<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import type { PaletteEntry } from '../model/types'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
const query = ref('')
const input = ref<HTMLInputElement | null>(null)

const TITLES: Record<string, string> = {
  access: 'Access',
  endpoints: 'Endpoints',
  evidence: 'Evidence',
  external: 'External',
  network: 'Network',
  security_controls: 'Security controls',
  targets: 'Targets',
  traffic_emulation: 'Traffic and emulation',
}

const groups = computed(() => {
  const q = query.value.trim().toLowerCase()
  const hits = d.palette.filter(
    (p) =>
      !q ||
      p.display_name.toLowerCase().includes(q) ||
      p.id.includes(q) ||
      p.description.toLowerCase().includes(q) ||
      p.category.includes(q) ||
      p.node_type.includes(q),
  )
  const by = new Map<string, PaletteEntry[]>()
  for (const p of hits) by.set(p.category, [...(by.get(p.category) ?? []), p])
  return [...by.entries()]
    .sort(([a], [b]) => (TITLES[a] ?? a).localeCompare(TITLES[b] ?? b))
    .map(([cat, items]) => ({ cat, title: TITLES[cat] ?? cat.replace(/_/g, ' '), items }))
})

function add(p: PaletteEntry) {
  d.addComponent(p)
}
function drag(e: DragEvent, p: PaletteEntry) {
  if (!p.selectable) return e.preventDefault()
  e.dataTransfer?.setData('application/x-range-component', p.id)
  if (e.dataTransfer) e.dataTransfer.effectAllowed = 'copy'
}
function enterAdds() {
  const first = groups.value.flatMap((g) => g.items).find((p) => p.selectable)
  if (first) add(first)
}

onMounted(() => nextTick(() => input.value?.focus()))
</script>

<template>
  <aside class="side-panel creator" data-testid="node-creator" aria-label="Node creator">
    <header>
      <h2>{{ d.pendingConnect ? `Connect to ${d.pendingConnect.node}:${d.pendingConnect.port}` : 'Add a node' }}</h2>
      <button class="icon-btn" title="Close (Esc)" aria-label="Close node creator" @click="d.closePanel()"><Icon name="close" /></button>
    </header>
    <label class="search">
      <Icon name="search" :size="16" />
      <input
        ref="input"
        v-model="query"
        type="search"
        placeholder="Search components…"
        data-testid="creator-search"
        @keydown.enter.prevent="enterAdds"
      />
    </label>
    <div class="scroll">
      <p v-if="d.paletteError" class="err">Could not load the catalog: {{ d.paletteError }}</p>
      <p v-else-if="groups.length === 0" class="muted">No component matches “{{ query }}”.</p>
      <section v-for="g in groups" :key="g.cat">
        <h3>{{ g.title }}</h3>
        <button
          v-for="p in g.items"
          :key="p.id"
          class="creator-item"
          :class="{ disabled: !p.selectable }"
          :draggable="p.selectable"
          :title="p.selectable ? p.description : `${p.display_name} is ${p.status} and cannot be used yet`"
          :data-testid="`creator-item-${p.id}`"
          @click="add(p)"
          @dragstart="drag($event, p)"
        >
          <span class="icon"><Icon :name="p.node_type" :size="20" /></span>
          <span class="text">
            <span class="name">{{ p.display_name }}</span>
            <span class="desc">{{ p.description }}</span>
          </span>
          <span v-if="!p.selectable" class="tag">{{ p.status }}</span>
        </button>
      </section>
    </div>
  </aside>
</template>
