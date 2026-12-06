<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { ShellIcon, useAuth } from '../../../shell'
import { ADMIN_NAV_ITEMS } from '../navSpecs'

const auth = useAuth()
const route = useRoute()

const visibleTabs = computed(() =>
  ADMIN_NAV_ITEMS.filter((item) =>
    auth.hasPermissions(item.requiredPermissions, item.permissionMode ?? 'all'),
  ),
)

function isActive(targetPath: string): boolean {
  return route.path === targetPath || route.path.startsWith(`${targetPath}/`)
}
</script>

<template>
  <nav
    v-if="visibleTabs.length > 1"
    aria-label="Administration sections"
    class="cr-admin-subnav"
    data-testid="admin-subnav"
  >
    <RouterLink
      v-for="tab in visibleTabs"
      :key="tab.id"
      :to="tab.to"
      class="cr-admin-subnav-link"
      :class="{ active: isActive(tab.to) }"
      :aria-current="isActive(tab.to) ? 'page' : undefined"
      :data-testid="`admin-tab-${tab.id}`"
    >
      <ShellIcon :name="tab.icon ?? 'admin'" :size="15" />
      <span>{{ tab.label }}</span>
    </RouterLink>
  </nav>
</template>

<style scoped>
.cr-admin-subnav {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 6px;
  margin-bottom: 18px;
  background: var(--cr-surface);
  border: 1px solid var(--cr-border);
  border-radius: var(--cr-radius);
}

.cr-admin-subnav-link {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 6px 12px;
  border-radius: var(--cr-radius-sm);
  font-size: 13px;
  font-weight: 550;
  color: var(--cr-ink-secondary);
  text-decoration: none;
  border: 1px solid transparent;
}

.cr-admin-subnav-link:hover {
  background: var(--cr-surface-hover);
  color: var(--cr-ink);
}

.cr-admin-subnav-link.active {
  background: var(--cr-primary-soft);
  color: var(--cr-ink);
  border-color: var(--cr-primary);
  font-weight: 650;
}
</style>
