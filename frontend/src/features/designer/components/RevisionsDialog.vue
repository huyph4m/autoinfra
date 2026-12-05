<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { authStore } from '../../../shell/auth/store'
import { loadIdentity } from '../api/client'
import type { DiffChange } from '../model/types'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
const against = ref<string>('')
const list = computed(() => d.revisions)

const activeRevisionId = computed(
  () =>
    d.scenario?.draft_revision_id ??
    d.scenario?.latest_approved_revision_id ??
    d.legacyRevision?.id ??
    null,
)

const canApprove = computed(() => {
  if (authStore.isAuthenticated.value) {
    return authStore.hasPermissions(['topology.approve'])
  }
  const hdr = loadIdentity()
  if (hdr) {
    return /template_owner|range_operator|security_approver|network_approver/.test(hdr.roles)
  }
  return false
})

watch(
  () => d.revisions,
  (r) => {
    if (r.length > 1 && (!against.value || !r.some((item) => item.id === against.value))) {
      against.value = r[r.length - 2].id
    } else if (r.length === 1 && !against.value) {
      against.value = r[0].id
    }
  },
  { immediate: true },
)

const when = (iso: string) => iso.replace('T', ' ').slice(0, 19)
const SYMBOL = { added: '+', removed: '−', changed: '~' } as const

function text(c: DiffChange): string {
  const what = `${c.entity} ${c.ref}`.trim()
  return c.kind === 'changed'
    ? `${what}: ${c.field} ${JSON.stringify(c.old)} → ${JSON.stringify(c.new)}`
    : what
}
</script>

<template>
  <div class="modal-backdrop" @click.self="d.closeDialog()">
    <div class="modal wide" role="dialog" aria-modal="true" aria-label="Revisions" data-testid="revisions-dialog">
      <header>
        <h2>Revisions</h2>
        <button type="button" class="icon-btn" aria-label="Close revisions" @click="d.closeDialog()">
          <Icon name="close" />
        </button>
      </header>
      <p v-if="!d.scenario" class="muted pad">
        Save the scenario first; its immutable revisions and working draft appear here.
      </p>
      <div v-else class="revs">
        <table>
          <thead>
            <tr>
              <th scope="col">Revision</th>
              <th scope="col">Status</th>
              <th scope="col">Saved</th>
              <th scope="col">Hash</th>
              <th scope="col"><span class="cr-sr-only">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="r in list"
              :key="r.id"
              :class="{ current: r.id === activeRevisionId }"
              :data-testid="`rev-${r.id}`"
            >
              <td>
                {{ r.number != null ? `r${r.number}` : 'draft' }}
                <small class="muted">{{ r.id }}</small>
              </td>
              <td>
                <span class="status" :class="`st-${r.status}`">{{ r.status }}</span>
              </td>
              <td>{{ when(r.updated_at) }}</td>
              <td>
                <code>{{ r.content_hash.slice(7, 15) }}</code>
              </td>
              <td class="actions">
                <button
                  type="button"
                  class="btn small"
                  :disabled="r.id === activeRevisionId"
                  @click="d.loadRevision(r.id)"
                >
                  Open
                </button>
                <button
                  type="button"
                  class="btn small"
                  :disabled="r.id === against"
                  data-testid="diff-btn"
                  @click="d.showDiff(r.id, against)"
                >
                  Diff vs
                </button>
              </td>
            </tr>
          </tbody>
        </table>
        <label class="inline" style="margin-top: 10px">
          Compare against
          <select v-model="against" data-testid="diff-against">
            <option v-for="r in list" :key="r.id" :value="r.id">
              {{ r.number != null ? `r${r.number}` : 'draft' }} · {{ r.id }}
            </option>
          </select>
        </label>
        <div v-if="d.diff" class="diff" data-testid="diff-result">
          <h3>
            {{ d.diff.new_revision_id }} vs {{ d.diff.old_revision_id }}
            <span class="muted">
              +{{ d.diff.summary.added ?? 0 }} −{{ d.diff.summary.removed ?? 0 }} ~{{
                d.diff.summary.changed ?? 0
              }}
            </span>
          </h3>
          <p v-if="d.diff.is_empty" class="muted">
            No changes: the content hashes match (layout is never part of the diff).
          </p>
          <ul>
            <li v-for="(c, i) in d.diff.changes" :key="i" :class="`ch-${c.kind}`">
              <b>{{ SYMBOL[c.kind] }}</b> {{ text(c) }}
            </li>
          </ul>
        </div>
        <div class="foot" style="gap: 8px">
          <button
            v-if="d.scenario.status === 'in_review'"
            type="button"
            class="btn"
            data-testid="revisions-withdraw"
            @click="d.withdrawReview()"
          >
            Withdraw review
          </button>
          <button
            v-if="
              canApprove &&
              (d.scenario.status === 'in_review' || d.scenario.status === 'draft')
            "
            type="button"
            class="btn primary"
            data-testid="approve"
            @click="d.approveCurrent()"
          >
            Approve this draft…
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
