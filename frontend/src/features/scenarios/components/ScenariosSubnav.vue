<script setup lang="ts">
import { RouterLink, useRoute } from 'vue-router'
import { ShellIcon } from '../../../shell'

const route = useRoute()
const isTemplates = () => route.path === '/scenarios/templates'
const isCatalogue = () => route.path === '/scenarios'
</script>

<template>
  <nav class="cr-subnav" aria-label="Scenario workspace sections" data-testid="scenarios-subnav">
    <RouterLink
      to="/scenarios"
      class="cr-subnav-tab"
      :class="{ active: isCatalogue() }"
      :aria-current="isCatalogue() ? 'page' : undefined"
      data-testid="scenarios-tab-catalogue"
    >
      <ShellIcon name="scenarios" :size="16" />
      <span>Scenarios Catalogue</span>
    </RouterLink>
    <RouterLink
      to="/scenarios/templates"
      class="cr-subnav-tab"
      :class="{ active: isTemplates() }"
      :aria-current="isTemplates() ? 'page' : undefined"
      data-testid="scenarios-tab-templates"
    >
      <ShellIcon name="definitions" :size="16" />
      <span>Templates Gallery</span>
    </RouterLink>
  </nav>
</template>

<style scoped>
.cr-subnav {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px;
  background: var(--cr-surface);
  border: 1px solid var(--cr-border);
  border-radius: 10px;
  margin-bottom: 18px;
}
.cr-subnav-tab {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 6px 13px;
  border-radius: 7px;
  font-size: 13px;
  font-weight: 600;
  color: var(--cr-ink-secondary);
  text-decoration: none;
  transition: background 0.12s ease, color 0.12s ease;
}
.cr-subnav-tab:hover {
  background: var(--cr-surface-hover);
  color: var(--cr-ink);
}
.cr-subnav-tab.active {
  background: var(--cr-primary);
  color: var(--cr-primary-ink);
}
</style>
