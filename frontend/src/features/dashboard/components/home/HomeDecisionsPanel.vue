<script setup lang="ts">
import { RouterLink } from 'vue-router'
import { Icon, Panel, formatAge, useApprovals } from '../../../../shell'

// "Needs your decision" (export 04): the approvals inbox, newest first, deep-linked.
const props = defineProps<{ nowMs: number }>()
const { items, loading } = useApprovals()

function iconFor(kind: string): string {
  if (kind === 'scenario') return 'scenarios'
  if (kind === 'definition') return 'definitions'
  return 'runs'
}
</script>

<template>
  <Panel title="Needs your decision" flush test-id="home-decisions-panel">
    <p v-if="loading && items.length === 0" class="cr-home-empty" role="status">Loading…</p>
    <p v-else-if="items.length === 0" class="cr-home-empty">
      Nothing needs your decision. Reviews you can approve appear here; your own submissions need another approver.
    </p>
    <ul v-else class="cr-home-list">
      <li v-for="item in items.slice(0, 4)" :key="item.key">
        <RouterLink :to="item.to" class="cr-home-row">
          <span class="cr-home-row-icon" aria-hidden="true"><Icon :name="iconFor(item.kind)" :size="16" /></span>
          <span class="cr-home-row-body">
            <span class="cr-home-row-title">{{ item.title }}</span>
            <span class="cr-home-row-sub">{{ item.subtitle }}</span>
          </span>
          <span class="cr-home-row-meta">{{ formatAge(item.since, props.nowMs) }}</span>
          <Icon name="chevron-right" :size="16" />
        </RouterLink>
      </li>
    </ul>
  </Panel>
</template>
