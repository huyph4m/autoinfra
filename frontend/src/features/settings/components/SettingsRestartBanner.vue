<script setup lang="ts">
import { ShellIcon } from '../../../shell'
import type { PendingRestartView } from '../types'

defineProps<{
  pendingRestarts: readonly PendingRestartView[]
}>()

function formatCompact(val: unknown): string {
  if (val === null || val === undefined) return 'unset'
  if (typeof val === 'boolean') return val ? 'On' : 'Off'
  if (typeof val === 'string' || typeof val === 'number') return String(val)
  return JSON.stringify(val)
}
</script>

<template>
  <section
    v-if="pendingRestarts.length > 0"
    class="cr-banner cr-banner-warning cr-settings-restart-banner"
    aria-label="Changes waiting for server restart"
    data-testid="settings-restart-banner"
  >
    <ShellIcon name="warning" :size="18" />
    <div class="cr-settings-restart-body">
      <div class="cr-settings-restart-head">
        <strong>
          {{ pendingRestarts.length }}
          {{ pendingRestarts.length === 1 ? 'change is' : 'changes are' }} waiting for a server
          restart.
        </strong>
        <span>
          Stored values take effect at the next process start. The server cannot be restarted from
          the web UI.
        </span>
      </div>
      <ul class="cr-settings-restart-list">
        <li
          v-for="item in pendingRestarts"
          :key="item.key"
          :data-testid="`restart-banner-item-${item.key}`"
        >
          <router-link :to="`/settings/${item.page_id}`" class="cr-settings-restart-link">
            {{ item.label }}
          </router-link>
          <code class="cr-settings-mono">({{ item.key }})</code>
          <span>
            — active: <code class="cr-settings-mono">{{ formatCompact(item.effective_value) }}</code>,
            next start:
            <code class="cr-settings-mono">{{ formatCompact(item.pending_value) }}</code>
          </span>
        </li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
.cr-settings-restart-banner {
  margin-bottom: 18px;
}
.cr-settings-restart-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.cr-settings-restart-head {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  line-height: 1.45;
}
.cr-settings-restart-list {
  margin: 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12.5px;
}
.cr-settings-restart-link {
  color: inherit;
  font-weight: 650;
  text-decoration: underline;
}
.cr-settings-mono {
  font-family: var(--cr-mono);
  font-size: 12px;
}
</style>
