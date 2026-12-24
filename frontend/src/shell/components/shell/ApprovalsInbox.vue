<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { useApprovals } from '../../composables/approvals'
import Icon from '../Icon.vue'
import Popover from '../Popover.vue'

// Approvals inbox v1 (§6.1): items that need my decision, newest first, deep-linked.
const open = ref(false)
const { items, count, loading, refresh } = useApprovals()

const label = computed(() =>
  count.value === 0 ? 'Approvals, nothing needs your decision' : `Approvals, ${count.value} need your decision`,
)

watch(open, (isOpen) => {
  if (isOpen) void refresh()
})

function iconFor(kind: string): string {
  if (kind === 'scenario') return 'scenarios'
  if (kind === 'definition') return 'definitions'
  return 'runs'
}
</script>

<template>
  <Popover v-model:open="open" label="Needs your decision" panel-class="cr-popover-wide" test-id="shell-approvals-panel">
    <template #trigger="{ toggle, open: isOpen, panelId }">
      <button
        type="button"
        class="cr-topbar-btn"
        :aria-label="label"
        :aria-expanded="isOpen"
        :aria-controls="isOpen ? panelId : undefined"
        data-testid="shell-approvals"
        @click="toggle"
      >
        <Icon name="inbox" :size="20" />
        <span v-if="count > 0" class="cr-topbar-count" aria-hidden="true">{{ count }}</span>
      </button>
    </template>
    <template #default="{ close }">
      <div class="cr-popover-head"><span>Needs your decision</span></div>
      <p class="cr-popover-sub">Reviews you can approve. Your own submissions need another approver.</p>
      <div v-if="loading && items.length === 0" class="cr-popover-empty" role="status">Loading…</div>
      <div v-else-if="items.length === 0" class="cr-popover-empty">Nothing needs your decision.</div>
      <ul v-else class="cr-menu">
        <li v-for="item in items.slice(0, 5)" :key="item.key">
          <RouterLink :to="item.to" class="cr-menu-row" @click="close(false)">
            <Icon :name="iconFor(item.kind)" :size="16" />
            <div class="cr-menu-row-body">
              <span class="cr-menu-row-title">{{ item.title }}</span>
              <span class="cr-menu-row-sub">{{ item.subtitle }}</span>
            </div>
            <Icon name="chevron-right" :size="16" />
          </RouterLink>
        </li>
      </ul>
    </template>
  </Popover>
</template>
