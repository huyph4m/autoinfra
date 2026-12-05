<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import type { NoteData } from '../model/mapping'
import { useDesigner } from '../state/designer'

const props = defineProps<{ id: string; data: NoteData; selected?: boolean }>()
const d = useDesigner()
const area = ref<HTMLTextAreaElement | null>(null)
const COLORS = ['yellow', 'blue', 'green', 'pink']

const style = computed(() => ({
  width: `${props.data.width ?? 220}px`,
  height: `${props.data.height ?? 120}px`,
}))

function onChange(e: Event) {
  d.updateNote(props.id, { text: (e.target as HTMLTextAreaElement).value })
}

function saveSize() {
  const el = area.value?.parentElement
  if (!el) return
  const w = el.offsetWidth
  const h = el.offsetHeight
  if (w !== (props.data.width ?? 220) || h !== (props.data.height ?? 120)) {
    d.updateNote(props.id, { width: w, height: h })
  }
}

onMounted(() => {
  if (area.value && props.data.text === 'Note' && props.selected) area.value.select()
})
</script>

<template>
  <div
    class="sticky"
    :class="[`note-${data.color ?? 'yellow'}`, { selected }]"
    :style="style"
    :data-testid="`note-${id}`"
    @pointerup="saveSize"
  >
    <div class="note-bar nodrag-bar">
      <button
        v-for="c in COLORS"
        :key="c"
        type="button"
        class="swatch nodrag"
        :class="`note-${c}`"
        :title="`Colour: ${c}`"
        :aria-label="`Note colour ${c}`"
        @click.stop="d.updateNote(id, { color: c })"
      />
    </div>
    <textarea
      ref="area"
      class="nodrag nowheel"
      :value="data.text"
      aria-label="Sticky note text"
      @change="onChange"
    />
  </div>
</template>
