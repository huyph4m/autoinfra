<script setup lang="ts">
import { computed } from 'vue'
import { StatusBadge } from '../../../shell'
import type { StageProgressView, WorkflowView } from '../types'
import {
  type OverallProgressSummary,
  formatDurationSeconds,
  formatStageLabel,
} from '../utils'

const props = withDefaults(
  defineProps<{
    stages: StageProgressView[]
    workflow: WorkflowView | null
    progress: OverallProgressSummary
    selectedStage?: string | null
  }>(),
  {
    selectedStage: null,
  },
)

const emit = defineEmits<{
  'select-stage': [stage: string | null]
}>()

const barClass = computed(() => {
  if (props.progress.failed > 0) return 'is-failed'
  if (props.progress.running > 0) return 'is-running'
  if (props.progress.total > 0 && props.progress.succeeded === props.progress.total) {
    return 'is-succeeded'
  }
  return 'is-pending'
})

function toggleStage(stageName: string) {
  emit('select-stage', props.selectedStage === stageName ? null : stageName)
}
</script>

<template>
  <div class="cr-stage-pipeline" data-testid="instance-stage-pipeline">
    <div class="cr-pipeline-head">
      <div class="cr-pipeline-summary">
        <span class="cr-pipeline-title">
          {{ workflow ? `${formatStageLabel(workflow.kind)} Pipeline` : 'Workflow Pipeline' }}
        </span>
        <span class="cr-pipeline-counts" data-testid="instance-overall-progress-text">
          {{ progress.succeeded }} / {{ progress.total }} steps succeeded ({{ progress.percent }}%)
          <template v-if="progress.running > 0"> · {{ progress.running }} running</template>
          <template v-if="progress.failed > 0"> · {{ progress.failed }} failed</template>
          <template v-if="progress.pending > 0"> · {{ progress.pending }} pending</template>
        </span>
      </div>
      <button
        v-if="selectedStage"
        type="button"
        class="cr-btn cr-btn-sm cr-btn-ghost"
        data-testid="stage-filter-clear"
        @click="emit('select-stage', null)"
      >
        Clear stage filter ({{ formatStageLabel(selectedStage) }})
      </button>
    </div>

    <div
      class="cr-progress-track"
      role="progressbar"
      aria-label="Overall workflow step progress"
      :aria-valuenow="progress.percent"
      aria-valuemin="0"
      aria-valuemax="100"
      :aria-valuetext="`${progress.succeeded} of ${progress.total} steps succeeded (${progress.percent}%)`"
      data-testid="instance-overall-progress-bar"
    >
      <div
        class="cr-progress-fill"
        :class="barClass"
        :style="{ width: `${progress.percent}%` }"
      />
    </div>

    <ol v-if="stages.length > 0" class="cr-stages-rail" aria-label="Provisioning stages">
      <li v-for="st in stages" :key="st.stage" class="cr-stage-slot">
        <button
          type="button"
          class="cr-stage-pill"
          :class="[
            `is-${st.status}`,
            { 'is-selected': selectedStage === st.stage },
          ]"
          :aria-pressed="selectedStage === st.stage"
          :data-testid="`stage-pill-${st.stage}`"
          @click="toggleStage(st.stage)"
        >
          <div class="cr-stage-pill-top">
            <span class="cr-stage-order">{{ st.order }}</span>
            <span class="cr-stage-name">{{ formatStageLabel(st.stage) }}</span>
            <StatusBadge :status="st.status" />
          </div>
          <div class="cr-stage-pill-meta">
            <span>{{ st.succeeded }}/{{ st.steps }} steps</span>
            <span v-if="st.duration_seconds !== null">{{ formatDurationSeconds(st.duration_seconds) }}</span>
            <code v-if="st.error_code" class="cr-error-code">{{ st.error_code }}</code>
          </div>
        </button>
      </li>
    </ol>
  </div>
</template>

<style scoped>
.cr-stage-pipeline {
  padding: 12px 14px;
  border-radius: 10px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  margin-bottom: 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.cr-pipeline-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.cr-pipeline-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 10px;
}
.cr-pipeline-title {
  font-size: 13px;
  font-weight: 700;
  color: var(--cr-ink);
}
.cr-pipeline-counts {
  font-size: 12px;
  font-family: var(--cr-mono);
  color: var(--cr-ink-secondary);
}
.cr-progress-track {
  width: 100%;
  height: 8px;
  border-radius: 999px;
  background: var(--cr-neutral-bg);
  overflow: hidden;
  border: 1px solid var(--cr-border);
}
.cr-progress-fill {
  height: 100%;
  border-radius: 999px;
  transition: width 0.25s ease;
}
.cr-progress-fill.is-succeeded {
  background: var(--cr-success-ink);
}
.cr-progress-fill.is-running {
  background: var(--cr-info-ink);
}
.cr-progress-fill.is-failed {
  background: var(--cr-danger-ink);
}
.cr-progress-fill.is-pending {
  background: var(--cr-neutral-ink);
}
.cr-stages-rail {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(175px, 1fr));
  gap: 8px;
}
.cr-stage-slot {
  min-width: 0;
}
.cr-stage-pill {
  width: 100%;
  text-align: left;
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid var(--cr-border);
  background: var(--cr-surface);
  color: var(--cr-ink);
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.cr-stage-pill:hover {
  background: var(--cr-surface-hover);
  border-color: var(--cr-border-strong);
}
.cr-stage-pill:focus-visible {
  outline: 2px solid var(--cr-focus-ring);
  outline-offset: 2px;
}
.cr-stage-pill.is-selected {
  border-color: var(--cr-primary);
  box-shadow: 0 0 0 1px var(--cr-primary);
}
.cr-stage-pill.is-succeeded {
  border-left: 3px solid var(--cr-success-ink);
}
.cr-stage-pill.is-running {
  border-left: 3px solid var(--cr-info-ink);
}
.cr-stage-pill.is-failed {
  border-left: 3px solid var(--cr-danger-ink);
}
.cr-stage-pill.is-pending {
  border-left: 3px solid var(--cr-neutral-border);
}
.cr-stage-pill-top {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.cr-stage-order {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  font-family: var(--cr-mono);
  background: var(--cr-neutral-bg);
  color: var(--cr-neutral-ink);
  flex-shrink: 0;
}
.cr-stage-name {
  font-size: 12.5px;
  font-weight: 650;
  color: var(--cr-ink);
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cr-stage-pill-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  font-family: var(--cr-mono);
  color: var(--cr-ink-secondary);
}
</style>
