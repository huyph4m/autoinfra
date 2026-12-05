<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { DiffChange } from '../model/types'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
const against = ref<string>('')
const list = computed(() => d.revisions)
watch(
  () => d.revisions,
  (r) => {
    if (!against.value && r.length > 1) against.value = r[r.length - 2].id
  },
  { immediate: true },
)
const when = (iso: string) => iso.replace('T', ' ').slice(0, 19)
const SYMBOL = { added: '+', removed: '−', changed: '~' } as const
function text(c: DiffChange): string {
  const what = `${c.entity} ${c.ref}`.trim()
  return c.kind === 'changed' ? `${what}: ${c.field} ${JSON.stringify(c.old)} → ${JSON.stringify(c.new)}` : what
}
</script>

<template>
  <div class="modal-backdrop" @click.self="d.closeDialog()">
    <div class="modal wide" role="dialog" aria-label="Revisions" data-testid="revisions-dialog">
      <header>
        <h2>Revisions</h2>
        <button class="icon-btn" aria-label="Close revisions" @click="d.closeDialog()"><Icon name="close" /></button>
      </header>
      <p v-if="!d.revision" class="muted pad">Save the topology first; its revisions appear here.</p>
      <div v-else class="revs">
        <table>
          <thead><tr><th>Revision</th><th>Status</th><th>Saved</th><th>Hash</th><th /></tr></thead>
          <tbody>
            <tr v-for="r in list" :key="r.id" :class="{ current: r.id === d.revision.id }" :data-testid="`rev-${r.id}`">
              <td>{{ r.number != null ? `r${r.number}` : 'draft' }} <small class="muted">{{ r.id }}</small></td>
              <td><span class="status" :class="`st-${r.status}`">{{ r.status }}</span></td>
              <td>{{ when(r.updated_at) }}</td>
              <td><code>{{ r.content_hash.slice(7, 15) }}</code></td>
              <td class="actions">
                <button class="btn small" :disabled="r.id === d.revision.id" @click="d.loadRevision(r.id)">Open</button>
                <button class="btn small" :disabled="r.id === against" data-testid="diff-btn" @click="d.showDiff(r.id, against)">Diff vs</button>
              </td>
            </tr>
          </tbody>
        </table>
        <label class="inline">
          Compare against
          <select v-model="against" data-testid="diff-against">
            <option v-for="r in list" :key="r.id" :value="r.id">{{ r.number != null ? `r${r.number}` : 'draft' }} · {{ r.id }}</option>
          </select>
        </label>
        <div v-if="d.diff" class="diff" data-testid="diff-result">
          <h3>
            {{ d.diff.new_revision_id }} vs {{ d.diff.old_revision_id }}
            <span class="muted">+{{ d.diff.summary.added ?? 0 }} −{{ d.diff.summary.removed ?? 0 }} ~{{ d.diff.summary.changed ?? 0 }}</span>
          </h3>
          <p v-if="d.diff.is_empty" class="muted">No changes: the content hashes match (layout is never part of the diff).</p>
          <ul>
            <li v-for="(c, i) in d.diff.changes" :key="i" :class="`ch-${c.kind}`">
              <b>{{ SYMBOL[c.kind] }}</b> {{ text(c) }}
            </li>
          </ul>
        </div>
        <div class="foot">
          <button v-if="d.revision.status === 'draft'" class="btn" data-testid="approve" @click="d.approveCurrent()">Approve this draft…</button>
        </div>
      </div>
    </div>
  </div>
</template>
