<script setup lang="ts">
import { RouterLink } from 'vue-router'
import { StatusBadge, formatClock, formatStatusSentence, truncateMiddle } from '../../../shell'
import type { RangeRunRow } from '../types'

/**
 * Runs on one range with their evidence validity (UX-002: the range owns its runs and evidence).
 * Validity words only — valid, partial, invalid, evidence failed — never pass/fail (§9.11).
 */

const props = defineProps<{ runs: readonly RangeRunRow[]; loading: boolean; compact: boolean }>()

function statusLabel(run: RangeRunRow): string {
  if (run.state === 'draft' && run.approval_required_roles?.length) {
    return `${run.approvals?.length ?? 0} of ${run.approval_required_roles.length} approvals`
  }
  return formatStatusSentence(run.state)
}

function statusKey(run: RangeRunRow): string {
  if (run.state === 'draft' && run.approval_required_roles?.length) return 'waiting_for_approval'
  return run.state
}

function validityLabel(v: string): string {
  return v === 'failed' ? 'Evidence failed' : formatStatusSentence(v)
}
</script>

<template>
  <p v-if="props.loading && props.runs.length === 0" class="cr-range-empty" role="status">Loading runs…</p>
  <p v-else-if="props.runs.length === 0" class="cr-range-empty">
    No runs on this range yet. Resolve a test case against it to plan the first run.
  </p>
  <div v-else class="cr-table-scroll">
    <table class="cr-table" data-testid="range-runs-table">
      <caption>Runs on this range</caption>
      <thead>
        <tr>
          <th scope="col">Run</th>
          <th scope="col">Status</th>
          <th scope="col">Test case</th>
          <th scope="col">Evidence</th>
          <th scope="col">Started</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="run in props.compact ? props.runs.slice(0, 5) : props.runs" :key="run.id" :data-testid="`range-run-${run.id}`">
          <td>
            <RouterLink :to="`/operations/runs/${encodeURIComponent(run.id)}`" class="cr-object-link">
              {{ run.test_case?.test_case_id ?? 'Run' }}
            </RouterLink>
            <span class="cr-id cr-gap-left" :title="run.id">{{ truncateMiddle(run.id, 14) }}</span>
          </td>
          <td><StatusBadge :status="statusKey(run)" :label="statusLabel(run)" /></td>
          <td><span class="cr-id">{{ run.test_case?.test_case_id ?? '—' }}</span></td>
          <td>
            <RouterLink
              v-if="run.result?.validity"
              :to="`/operations/evidence/${encodeURIComponent(run.id)}`"
              class="cr-plain-link"
              :aria-label="`Evidence for ${run.id}: ${validityLabel(run.result.validity)}`"
            >
              <StatusBadge :status="run.result.validity" :label="validityLabel(run.result.validity)" />
            </RouterLink>
            <span v-else class="cr-text-tertiary">—</span>
          </td>
          <td class="cr-num">{{ formatClock(run.created_at) }}</td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
