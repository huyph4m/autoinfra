<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { useJobs } from '../../composables/jobs'
import Icon from '../Icon.vue'
import Popover from '../Popover.vue'
import StatusBadge from '../StatusBadge.vue'

// Jobs tray v1 (S-08): asynchronous operations started in this session.
const open = ref(false)
const { jobs, activeJobs, clearFinished } = useJobs()

const buttonLabel = computed(() => {
  const n = activeJobs.value.length
  return n === 0 ? 'Jobs, none running' : `Jobs, ${n} running`
})

function kindLabel(kind: string): string {
  const cleaned = kind.replace(/[._]+/g, ' ').trim()
  return cleaned.charAt(0).toUpperCase() + cleaned.slice(1)
}

function subjectLink(subjectType: string, subjectId: string): string | null {
  if (subjectType === 'instance' || subjectId.startsWith('ins_')) return `/instances/${encodeURIComponent(subjectId)}`
  if (subjectType === 'run' || subjectId.startsWith('run_')) return `/operations/runs/${encodeURIComponent(subjectId)}`
  return null
}
</script>

<template>
  <Popover v-model:open="open" label="Recent jobs" panel-class="cr-popover-wide" test-id="shell-jobs-panel">
    <template #trigger="{ toggle, open: isOpen, panelId }">
      <button
        type="button"
        class="cr-topbar-btn"
        :aria-label="buttonLabel"
        :aria-expanded="isOpen"
        :aria-controls="isOpen ? panelId : undefined"
        data-testid="shell-jobs"
        @click="toggle"
      >
        <Icon name="spinner" :size="20" :spin="activeJobs.length > 0" />
        <span v-if="activeJobs.length > 0" class="cr-topbar-btn-label" aria-hidden="true">
          {{ activeJobs.length === 1 ? '1 job' : `${activeJobs.length} jobs` }}
        </span>
      </button>
    </template>
    <div class="cr-popover-head">
      <span>Recent jobs</span>
      <button
        v-if="jobs.length > activeJobs.length"
        type="button"
        class="cr-btn cr-btn-sm cr-btn-ghost"
        @click="clearFinished"
      >
        Clear finished
      </button>
    </div>
    <p class="cr-popover-sub">Operations started in this browser session.</p>
    <div v-if="jobs.length === 0" class="cr-popover-empty">No jobs yet. Launching, resetting or tearing down a range shows progress here.</div>
    <ul v-else class="cr-menu">
      <li v-for="job in jobs" :key="job.id">
        <component
          :is="subjectLink(job.subjectType, job.subjectId) ? RouterLink : 'div'"
          :to="subjectLink(job.subjectType, job.subjectId) ?? undefined"
          class="cr-menu-row"
        >
          <div class="cr-menu-row-body">
            <span class="cr-menu-row-title">{{ kindLabel(job.kind) }}</span>
            <span class="cr-menu-row-sub">
              <span class="cr-mono">{{ job.subjectId }}</span>
              <template v-if="job.errorCode"> · <span class="cr-mono">{{ job.errorCode }}</span></template>
            </span>
          </div>
          <StatusBadge :status="job.status" />
        </component>
      </li>
    </ul>
  </Popover>
</template>
