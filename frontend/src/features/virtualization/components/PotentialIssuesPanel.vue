<script setup lang="ts">
import { computed, useId } from 'vue'
import { RouterLink } from 'vue-router'
import { ShellIcon, StatusBadge, type BadgeTone } from '../../../shell'
import { formatCount } from '../formatters'
import type { IssuesSummaryView } from '../types'

const props = withDefaults(
  defineProps<{
    issues: IssuesSummaryView | null
    expandedCodes: readonly string[]
    simulated?: boolean
  }>(),
  {
    simulated: false,
  },
)

const emit = defineEmits<{
  'toggle-rule': [code: string]
}>()

const headingId = `cr-virt-issues-h-${useId()}`

const rules = computed(() => props.issues?.rules ?? [])
const totalIssues = computed(() => props.issues?.total_issues ?? 0)

const anySimulated = computed(() => {
  if (props.simulated) return true
  return (props.issues?.items ?? []).some((i) => i.simulated)
})

function severityTone(sev: string): BadgeTone {
  if (sev === 'error') return 'danger'
  if (sev === 'warning') return 'warning'
  return 'info'
}

function isExpanded(code: string): boolean {
  return props.expandedCodes.includes(code)
}
</script>

<template>
  <section
    class="cr-card cr-virt-panel"
    :aria-labelledby="headingId"
    data-testid="virt-issues-panel"
  >
    <div class="cr-virt-panel-head">
      <div class="cr-virt-panel-title-wrap">
        <ShellIcon name="warning" :size="16" />
        <h2 :id="headingId" class="cr-virt-panel-title">Potential issues</h2>
        <StatusBadge
          :status="totalIssues > 0 ? 'warning' : 'healthy'"
          :tone="totalIssues > 0 ? 'warning' : 'success'"
          :label="`${formatCount(totalIssues)} total`"
          data-testid="virt-issues-total-badge"
        />
        <StatusBadge
          v-if="anySimulated"
          status="info"
          tone="info"
          label="Simulated"
          :dot="false"
          data-testid="virt-issues-simulated-badge"
        />
      </div>
    </div>

    <p v-if="issues" class="cr-virt-subtle-note" data-testid="virt-issues-thresholds">
      Thresholds: CPU &gt; {{ issues.thresholds.host_cpu_percent }}% · Memory &gt;
      {{ issues.thresholds.host_memory_percent }}% · Datastore &gt;
      {{ issues.thresholds.datastore_used_percent }}%
    </p>

    <p v-if="rules.length === 0" class="cr-virt-empty-note" data-testid="virt-issues-empty">
      No potential issues detected across the current scope.
    </p>

    <ul v-else class="cr-virt-issue-rules" data-testid="virt-issues-rules-list">
      <li
        v-for="rule in rules"
        :key="rule.code"
        class="cr-virt-issue-rule"
        :data-testid="`issue-rule-${rule.code}`"
      >
        <button
          type="button"
          class="cr-virt-issue-btn"
          :aria-expanded="isExpanded(rule.code)"
          :data-testid="`issue-rule-toggle-${rule.code}`"
          @click="emit('toggle-rule', rule.code)"
        >
          <ShellIcon
            :name="isExpanded(rule.code) ? 'chevron-down' : 'chevron-right'"
            :size="14"
          />
          <span
            class="cr-virt-issue-count"
            :class="`is-${rule.severity}`"
            :data-testid="`issue-rule-count-${rule.code}`"
          >
            {{ formatCount(rule.count) }}
          </span>
          <div class="cr-virt-issue-label-wrap">
            <code class="cr-virt-issue-code">{{ rule.code }}</code>
            <span class="cr-virt-issue-title">{{ rule.title }}</span>
          </div>
          <StatusBadge :status="rule.severity" :tone="severityTone(rule.severity)" />
        </button>

        <div
          v-if="isExpanded(rule.code)"
          class="cr-virt-issue-details"
          :data-testid="`issue-rule-items-${rule.code}`"
        >
          <p class="cr-virt-subtle-note" style="margin: 0 0 8px">
            {{ rule.description }}
          </p>
          <p v-if="rule.items.length === 0" class="cr-virt-subtle-note" style="margin: 0">
            No affected subjects for this rule.
          </p>
          <ul v-else class="cr-virt-issue-subjects">
            <li
              v-for="(item, idx) in rule.items"
              :key="`${item.platform_id}:${item.subject_id}:${idx}`"
              class="cr-virt-issue-subject"
              :data-testid="`issue-subject-${rule.code}-${item.subject_name}`"
            >
              <div class="cr-virt-issue-subject-head">
                <strong>{{ item.subject_name }}</strong>
                <span class="cr-virt-kind-tag">{{ item.subject_kind }}</span>
                <span class="cr-virt-subtle-note">{{ item.platform_name }}</span>
                <StatusBadge
                  v-if="item.simulated"
                  status="info"
                  tone="info"
                  label="Simulated"
                  :dot="false"
                />
                <RouterLink
                  v-if="item.instance_id"
                  :to="`/instances/${encodeURIComponent(item.instance_id)}`"
                  class="cr-virt-link"
                >
                  {{ item.instance_title || item.instance_id }}
                </RouterLink>
              </div>
              <div class="cr-virt-issue-subject-detail">{{ item.detail }}</div>
            </li>
          </ul>
        </div>
      </li>
    </ul>
  </section>
</template>
