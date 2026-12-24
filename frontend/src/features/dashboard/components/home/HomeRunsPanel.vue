<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import {
  type ListResponse,
  OverflowMenu,
  Panel,
  StatusBadge,
  apiClient,
  formatClock,
  formatStatusSentence,
  truncateMiddle,
  useAuth,
} from '../../../../shell'

// "Recent runs" (export 04): runs with their range (typed links instead of IDs, UX-002) and the
// evidence validity words only — never pass/fail.
interface RunRow {
  id: string
  state: string
  range_id: string | null
  reservation_id: string
  requested_by: string
  test_case: { test_case_id?: string }
  approvals: unknown[]
  approval_required_roles: string[]
  end_condition: string | null
  result: { validity?: string } | null
  created_at: string
}

interface InstanceRow {
  id: string
  title: string
  range_id: string | null
  reservation_id: string
}

const auth = useAuth()
const router = useRouter()
const runs = ref<RunRow[]>([])
const ranges = ref<Map<string, InstanceRow>>(new Map())
const loaded = ref(false)

const canViewRuns = computed(() => auth.hasPermissions(['run.view', 'run.approve'], 'any'))

async function load() {
  try {
    const res = await apiClient.get<ListResponse<RunRow>>('/runs', { limit: 8, sort: '-created_at' })
    runs.value = res.items ?? []
  } catch {
    runs.value = []
  }
  if (auth.hasPermission('range.view') && runs.value.length) {
    try {
      const res = await apiClient.get<ListResponse<InstanceRow>>('/instances', { limit: 200, state: 'all' })
      const map = new Map<string, InstanceRow>()
      for (const inst of res.items ?? []) {
        if (inst.range_id) map.set(inst.range_id, inst)
        map.set(inst.reservation_id, inst)
      }
      ranges.value = map
    } catch {
      ranges.value = new Map()
    }
  }
  loaded.value = true
}

onMounted(() => {
  if (canViewRuns.value) void load()
})

function rangeOf(run: RunRow): InstanceRow | null {
  return (run.range_id && ranges.value.get(run.range_id)) || ranges.value.get(run.reservation_id) || null
}

function phaseOf(run: RunRow): string {
  if (run.state === 'draft' && run.approval_required_roles?.length) {
    return `${run.approvals?.length ?? 0} of ${run.approval_required_roles.length} approvals`
  }
  if (run.end_condition) return formatStatusSentence(run.end_condition)
  return formatStatusSentence(run.state)
}

function requesterOf(run: RunRow): string {
  const me = auth.state.user
  if (me && run.requested_by === me.id) return me.display_name || me.login
  return run.requested_by
}

function validityOf(run: RunRow): string | null {
  return run.result?.validity ?? null
}

function onAction(run: RunRow, id: string) {
  if (id === 'open') void router.push(`/operations/runs/${encodeURIComponent(run.id)}`)
  if (id === 'evidence') void router.push(`/operations/evidence/${encodeURIComponent(run.id)}`)
}
</script>

<template>
  <Panel v-if="canViewRuns" title="Recent runs" flush test-id="home-runs-panel">
    <template #actions>
      <RouterLink to="/operations/runs" class="cr-btn cr-btn-sm cr-btn-ghost">All runs</RouterLink>
    </template>
    <p v-if="loaded && runs.length === 0" class="cr-home-empty">
      No runs yet. Resolve a test case against a range to plan one.
    </p>
    <div v-else class="cr-table-scroll">
      <table class="cr-table">
        <caption>Recent evaluation runs</caption>
        <thead>
          <tr>
            <th scope="col">Run</th>
            <th scope="col">Status</th>
            <th scope="col">Range</th>
            <th scope="col">Phase</th>
            <th scope="col">Evidence</th>
            <th scope="col">Started</th>
            <th scope="col">Requested by</th>
            <th scope="col" class="cr-col-actions"><span class="cr-sr-only">Actions</span></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="run in runs" :key="run.id">
            <td>
              <RouterLink :to="`/operations/runs/${encodeURIComponent(run.id)}`" class="cr-home-link">
                {{ run.test_case?.test_case_id ?? 'Run' }}
              </RouterLink>
              <span class="cr-id cr-home-gap" :title="run.id">{{ truncateMiddle(run.id, 14) }}</span>
            </td>
            <td><StatusBadge :status="run.state" :label="formatStatusSentence(run.state)" /></td>
            <td>
              <RouterLink v-if="rangeOf(run)" :to="`/instances/${encodeURIComponent(rangeOf(run)!.id)}`" class="cr-home-link">
                {{ rangeOf(run)!.title }}
              </RouterLink>
              <span v-else class="cr-id" :title="run.range_id ?? run.reservation_id">{{ truncateMiddle(run.range_id ?? run.reservation_id, 14) }}</span>
            </td>
            <td>{{ phaseOf(run) }}</td>
            <td>
              <StatusBadge
                v-if="validityOf(run)"
                :status="validityOf(run)!"
                :label="validityOf(run) === 'failed' ? 'Evidence failed' : formatStatusSentence(validityOf(run)!)"
              />
              <span v-else class="cr-text-tertiary">—</span>
            </td>
            <td class="cr-num">{{ formatClock(run.created_at) }}</td>
            <td><span :class="{ 'cr-id': run.requested_by.startsWith('usr_') }">{{ requesterOf(run) }}</span></td>
            <td class="cr-col-actions">
              <OverflowMenu
                :label="`Actions for run ${run.id}`"
                :actions="[
                  { id: 'open', label: 'Open run console', icon: 'runs' },
                  { id: 'evidence', label: 'Open evidence', icon: 'evidence' },
                ]"
                @select="(id) => onAction(run, id)"
              />
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </Panel>
</template>
