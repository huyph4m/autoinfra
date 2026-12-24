<script setup lang="ts">
import { RouterLink } from 'vue-router'
import { Icon, Panel, formatAge, useJobs } from '../../../../shell'

// "Recent jobs" (export 04, S-08): asynchronous operations started in this session.
const props = defineProps<{ nowMs: number }>()
const { jobs } = useJobs()

function iconFor(status: string): { name: string; tone: string; spin: boolean } {
  if (status === 'failed') return { name: 'x-circle', tone: 'danger', spin: false }
  if (status === 'succeeded') return { name: 'check-circle', tone: 'success', spin: false }
  return { name: 'spinner', tone: 'info', spin: true }
}

function titleOf(kind: string, status: string): string {
  const verb = kind.replace(/[._]+/g, ' ').trim()
  const label = verb.charAt(0).toUpperCase() + verb.slice(1)
  if (status === 'failed') return `${label} failed`
  if (status === 'succeeded') return `${label} finished`
  return label
}

function linkOf(subjectType: string, subjectId: string): string | null {
  if (subjectType === 'instance' || subjectId.startsWith('ins_')) return `/instances/${encodeURIComponent(subjectId)}`
  if (subjectType === 'run' || subjectId.startsWith('run_')) return `/operations/runs/${encodeURIComponent(subjectId)}`
  return null
}
</script>

<template>
  <Panel title="Recent jobs" flush test-id="home-jobs-panel">
    <p v-if="jobs.length === 0" class="cr-home-empty">
      No jobs started in this session. Launches, resets and teardowns report progress here and in the top bar.
    </p>
    <ul v-else class="cr-home-list">
      <li v-for="job in jobs.slice(0, 4)" :key="job.id">
        <component
          :is="linkOf(job.subjectType, job.subjectId) ? RouterLink : 'div'"
          :to="linkOf(job.subjectType, job.subjectId) ?? undefined"
          class="cr-home-row"
        >
          <span class="cr-home-job-icon" :class="`is-${iconFor(job.status).tone}`">
            <Icon :name="iconFor(job.status).name" :size="16" :spin="iconFor(job.status).spin" />
          </span>
          <span class="cr-home-row-body">
            <span class="cr-home-row-title">{{ titleOf(job.kind, job.status) }} · {{ job.subjectId }}</span>
            <span class="cr-home-row-sub">
              <template v-if="job.errorCode"><span class="cr-mono">{{ job.errorCode }}</span> · </template>{{ formatAge(job.updatedAt || job.createdAt, props.nowMs) }} ago
            </span>
          </span>
        </component>
      </li>
    </ul>
  </Panel>
</template>
