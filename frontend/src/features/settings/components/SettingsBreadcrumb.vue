<script setup lang="ts">
import { ShellIcon } from '../../../shell'

defineProps<{
  section?: string
  current: string
}>()
</script>

<template>
  <nav aria-label="Settings breadcrumb" class="cr-settings-breadcrumb" data-testid="settings-breadcrumb">
    <router-link to="/settings" class="cr-settings-bc-link" data-testid="settings-back-home">
      <ShellIcon name="chevron-left" :size="14" />
      <span>Settings &amp; Administration</span>
    </router-link>
    <template v-if="section">
      <span class="cr-settings-bc-sep" aria-hidden="true">/</span>
      <span class="cr-settings-bc-sec">{{ section }}</span>
    </template>
    <span class="cr-settings-bc-sep" aria-hidden="true">/</span>
    <span class="cr-settings-bc-cur" aria-current="page">{{ current }}</span>
  </nav>
</template>

<style scoped>
.cr-settings-breadcrumb {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--cr-ink-secondary);
  margin-bottom: 10px;
}
.cr-settings-bc-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--cr-info-ink);
  font-weight: 600;
  text-decoration: none;
}
.cr-settings-bc-link:hover {
  text-decoration: underline;
}
.cr-settings-bc-sep {
  color: var(--cr-ink-muted);
}
.cr-settings-bc-sec {
  font-size: 11.5px;
  font-weight: 700;
  letter-spacing: 0.05em;
  text-transform: uppercase;
  color: var(--cr-ink-muted);
}
.cr-settings-bc-cur {
  font-weight: 600;
  color: var(--cr-ink);
}
</style>
