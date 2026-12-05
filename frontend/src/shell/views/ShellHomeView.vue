<script setup lang="ts">
import { computed, inject } from 'vue'
import { RouterLink } from 'vue-router'
import { useAuth } from '../auth/store'
import EmptyState from '../components/EmptyState.vue'
import ShellIcon from '../components/ShellIcon.vue'
import StatusBadge from '../components/StatusBadge.vue'
import { t } from '../i18n/strings'
import {
  type FeatureModule,
  type NavItemSpec,
  extractNavItems,
} from '../registry'
import { SHELL_FEATURES_KEY } from '../router'

const auth = useAuth()
const features = inject< readonly FeatureModule[] >(SHELL_FEATURES_KEY, [])

const availableModules = computed<NavItemSpec[]>(() => {
  return extractNavItems(features).filter((item) =>
    auth.hasPermissions(item.requiredPermissions, item.permissionMode ?? 'all'),
  )
})
</script>

<template>
  <div data-testid="shell-home-view">
    <header class="cr-page-header">
      <div>
        <h1>{{ t('home.welcomeTitle') }}</h1>
        <p>{{ t('home.welcomeSubtitle') }}</p>
      </div>
      <StatusBadge status="active" :label="t('topbar.sessionActive')" />
    </header>

    <section class="cr-card" style="margin-bottom: 20px" aria-labelledby="cr-session-summary-heading">
      <h2 id="cr-session-summary-heading" style="margin: 0 0 12px; font-size: 15px">
        {{ t('home.permissionsTitle') }}
      </h2>
      <div style="display: flex; flex-wrap: wrap; gap: 16px; align-items: center; font-size: 13.5px">
        <div>
          <span style="color: var(--cr-ink-muted)">Signed in as: </span>
          <strong data-testid="home-user-name">{{ auth.state.user?.display_name }}</strong>
          <span style="color: var(--cr-ink-muted)"> ({{ auth.state.user?.login }})</span>
        </div>
        <div v-if="auth.state.activeTenant">
          <span style="color: var(--cr-ink-muted)">Active tenant: </span>
          <strong data-testid="home-active-tenant">{{ auth.state.activeTenant }}</strong>
        </div>
        <div style="display: flex; flex-wrap: wrap; gap: 6px; align-items: center">
          <StatusBadge
            v-if="auth.isPlatformAdmin.value"
            status="approved"
            label="Platform Admin"
            :dot="false"
          />
          <StatusBadge
            v-for="role in auth.activeRoles.value"
            :key="role"
            status="info"
            tone="info"
            :label="role"
            :dot="false"
          />
        </div>
      </div>
    </section>

    <section aria-label="Available workspace modules">
      <div v-if="availableModules.length > 0" class="cr-grid-cards">
        <RouterLink
          v-for="mod in availableModules"
          :key="mod.id"
          :to="mod.to"
          class="cr-module-card"
          :data-testid="`module-card-${mod.id}`"
        >
          <div class="cr-module-card-head">
            <div class="cr-module-icon" aria-hidden="true">
              <ShellIcon :name="mod.icon ?? mod.id" :size="20" />
            </div>
            <strong style="font-size: 15px">{{ mod.label }}</strong>
          </div>
          <span style="font-size: 13px; color: var(--cr-ink-muted)">
            Open {{ mod.label }} workspace →
          </span>
        </RouterLink>
      </div>
      <EmptyState
        v-else
        :title="t('home.noModules')"
        icon="lock"
      />
    </section>
  </div>
</template>
