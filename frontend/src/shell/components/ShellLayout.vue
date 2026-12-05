<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { ApiError, apiClient } from '../api/client'
import { useAuth } from '../auth/store'
import { useConfirm } from '../composables/confirm'
import { useTheme } from '../composables/theme'
import { useToasts } from '../composables/toasts'
import { t } from '../i18n/strings'
import {
  type FeatureModule,
  type ResolvedNavGroup,
  visibleNavGroups,
} from '../registry'
import ConfirmHost from './ConfirmHost.vue'
import ErrorBanner from './ErrorBanner.vue'
import ModalDialog from './ModalDialog.vue'
import ShellIcon from './ShellIcon.vue'
import StatusBadge from './StatusBadge.vue'
import ToastHost from './ToastHost.vue'

const props = defineProps<{
  features: readonly FeatureModule[]
}>()

const auth = useAuth()
const route = useRoute()
const router = useRouter()
const { theme, toggleTheme } = useTheme()
const { confirm } = useConfirm()
const toasts = useToasts()

const collapsed = ref(false)
const signingOut = ref(false)
const passwordModalOpen = ref(false)
const currentPassword = ref('')
const newPassword = ref('')
const passwordBusy = ref(false)
const passwordError = ref<ApiError | { code: string; message: string } | null>(null)

const currentPwId = `cr-pw-cur-${useId()}`
const newPwId = `cr-pw-new-${useId()}`
const tenantSelectId = `cr-tenant-sel-${useId()}`

const hasDedicatedDashboard = computed(() =>
  props.features.some((f) => f.id === 'dashboard' || f.routes.some((r) => r.path === '/dashboard')),
)

const navGroups = computed<ResolvedNavGroup[]>(() => {
  const groups = visibleNavGroups(props.features, (perms, mode) =>
    auth.hasPermissions(perms, mode),
  )
  if (hasDedicatedDashboard.value) {
    return groups
  }
  const overviewItem = {
    id: 'overview',
    label: t('nav.overview'),
    to: '/',
    icon: 'overview',
    navGroup: 'overview' as const,
    order: 1,
  }
  const existingOverview = groups.find((g) => g.group === 'overview')
  if (existingOverview) {
    return groups.map((g) =>
      g.group === 'overview' ? { ...g, items: [overviewItem, ...g.items] } : g,
    )
  }
  return [
    {
      group: 'overview',
      labelKey: 'nav.group.overview',
      items: [overviewItem],
    },
    ...groups,
  ]
})

const pageTitle = computed(() => {
  const metaTitle = route.meta?.title
  return typeof metaTitle === 'string' && metaTitle ? metaTitle : t('app.brand')
})

const isFullBleed = computed(() => Boolean(route.meta?.fullBleed))

const userInitials = computed(() => {
  const name = auth.state.user?.display_name || auth.state.user?.login || '?'
  return name.trim().slice(0, 2).toUpperCase()
})

function isNavItemActive(targetPath: string): boolean {
  if (targetPath === '/') return route.path === '/'
  return route.path === targetPath || route.path.startsWith(`${targetPath}/`)
}

async function onTenantSwitch(event: Event) {
  const next = (event.target as HTMLSelectElement).value
  if (next && next !== auth.state.activeTenant) {
    await auth.setActiveTenant(next)
    toasts.info(`Switched active tenant to ${next}.`)
  }
}

async function onSignOut() {
  if (signingOut.value) return
  signingOut.value = true
  try {
    await auth.signOut()
    await router.replace('/sign-in')
  } finally {
    signingOut.value = false
  }
}

function openPasswordModal() {
  currentPassword.value = ''
  newPassword.value = ''
  passwordError.value = null
  passwordModalOpen.value = true
}

async function onSubmitPasswordChange() {
  if (!currentPassword.value || !newPassword.value) {
    passwordError.value = {
      code: 'missing_credentials',
      message: 'Enter both your current password and a new password.',
    }
    return
  }
  const decision = await confirm({
    title: 'Change password and end active sessions?',
    message:
      'Changing your password immediately revokes every active browser and CLI session for your account.',
    confirmLabel: 'Change password',
    tone: 'danger',
  })
  if (!decision.confirmed) return

  passwordBusy.value = true
  passwordError.value = null
  try {
    await apiClient.post(
      '/auth/change-password',
      { current: currentPassword.value, new: newPassword.value },
      { skipAuthRedirect: true, responseType: 'void' },
    )
    passwordModalOpen.value = false
    await auth.signOut()
    await router.replace('/sign-in')
  } catch (err) {
    if (err instanceof ApiError) {
      passwordError.value = err
    } else if (err instanceof Error) {
      passwordError.value = { code: 'password_change_failed', message: err.message }
    }
  } finally {
    passwordBusy.value = false
  }
}
</script>

<template>
  <div class="cr-shell" data-testid="shell-layout">
    <a href="#main-workspace" class="cr-skip-link" data-testid="skip-to-main">
      {{ t('app.skipToMain') }}
    </a>

    <aside
      class="cr-rail"
      :class="{ collapsed }"
      :aria-label="t('nav.primaryLabel')"
      data-testid="nav-rail"
    >
      <div class="cr-rail-header">
        <div class="cr-brand-mark" aria-hidden="true">
          <ShellIcon name="brand" :size="19" />
        </div>
        <div v-if="!collapsed" class="cr-brand-text">
          <span class="cr-brand-title">{{ t('app.brand') }}</span>
          <span class="cr-brand-sub">{{ t('app.subtitle') }}</span>
        </div>
      </div>

      <nav class="cr-rail-nav" :aria-label="t('nav.primaryLabel')">
        <div
          v-for="section in navGroups"
          :key="section.group"
          class="cr-nav-group"
          :data-testid="`nav-group-${section.group}`"
        >
          <div v-if="!collapsed" class="cr-nav-group-label">
            {{ t(section.labelKey) }}
          </div>
          <RouterLink
            v-for="item in section.items"
            :key="item.id"
            :to="item.to"
            class="cr-nav-link"
            :class="{ active: isNavItemActive(item.to) }"
            :aria-current="isNavItemActive(item.to) ? 'page' : undefined"
            :title="collapsed ? item.label : undefined"
            :aria-label="collapsed ? item.label : undefined"
            :data-testid="`nav-item-${item.id}`"
          >
            <ShellIcon :name="item.icon ?? item.id" :size="18" />
            <span v-if="!collapsed" class="cr-nav-label">{{ item.label }}</span>
            <span v-if="!collapsed && item.badge" class="cr-nav-badge">{{ item.badge }}</span>
          </RouterLink>
        </div>
      </nav>

      <div class="cr-rail-footer">
        <button
          type="button"
          class="cr-rail-toggle"
          :aria-label="collapsed ? t('nav.expand') : t('nav.collapse')"
          :aria-expanded="!collapsed"
          data-testid="nav-rail-toggle"
          @click="collapsed = !collapsed"
        >
          <ShellIcon :name="collapsed ? 'chevron-right' : 'chevron-left'" :size="16" />
        </button>
      </div>
    </aside>

    <div class="cr-shell-body">
      <header class="cr-topbar" data-testid="shell-topbar">
        <span class="cr-topbar-title" data-testid="shell-page-title">{{ pageTitle }}</span>
        <div class="cr-topbar-spacer" />

        <div class="cr-topbar-meta">
          <!-- Tenant context pill / switcher -->
          <div v-if="auth.state.user" class="cr-tenant-pill" data-testid="shell-tenant-badge">
            <ShellIcon name="tenant" :size="14" />
            <template v-if="auth.state.user.tenants.length > 1">
              <label :for="tenantSelectId" style="margin: 0; font-size: 12px">
                {{ t('topbar.tenant') }}:
              </label>
              <select
                :id="tenantSelectId"
                class="cr-tenant-select"
                :value="auth.state.activeTenant ?? ''"
                data-testid="shell-tenant-select"
                @change="onTenantSwitch"
              >
                <option v-for="ten in auth.state.user.tenants" :key="ten" :value="ten">
                  {{ ten }}
                </option>
              </select>
            </template>
            <span v-else>{{ auth.state.activeTenant ?? 'platform' }}</span>
          </div>

          <StatusBadge
            v-if="auth.isPlatformAdmin.value"
            status="approved"
            label="Platform Admin"
            :dot="false"
          />

          <button
            type="button"
            class="cr-btn cr-btn-sm"
            :aria-label="theme === 'light' ? 'Switch to dark theme' : 'Switch to light theme'"
            data-testid="theme-toggle"
            @click="toggleTheme"
          >
            <ShellIcon :name="theme === 'light' ? 'moon' : 'sun'" :size="15" />
          </button>

          <button
            type="button"
            class="cr-btn cr-btn-sm"
            aria-label="Change password"
            data-testid="open-change-password"
            @click="openPasswordModal"
          >
            <ShellIcon name="key" :size="15" />
            <span>Password</span>
          </button>

          <div v-if="auth.state.user" class="cr-user-chip" data-testid="shell-user-chip">
            <span class="cr-user-avatar" aria-hidden="true">{{ userInitials }}</span>
            <span>{{ auth.state.user.display_name }}</span>
          </div>

          <button
            type="button"
            class="cr-btn cr-btn-sm"
            :disabled="signingOut"
            data-testid="shell-sign-out"
            @click="onSignOut"
          >
            <ShellIcon name="logout" :size="15" />
            <span>{{ signingOut ? t('topbar.signingOut') : t('topbar.signOut') }}</span>
          </button>
        </div>
      </header>

      <main
        id="main-workspace"
        class="cr-workspace-main"
        :class="{ 'full-bleed': isFullBleed }"
        tabindex="-1"
        data-testid="shell-main"
      >
        <slot />
      </main>
    </div>

    <ModalDialog
      :open="passwordModalOpen"
      title="Change Account Password"
      test-id="change-password-dialog"
      @close="passwordModalOpen = false"
    >
      <ErrorBanner
        v-if="passwordError"
        :error="passwordError"
        style="margin-bottom: 14px"
        dismissible
        @dismiss="passwordError = null"
      />
      <form id="cr-change-pw-form" novalidate @submit.prevent="onSubmitPasswordChange">
        <div class="cr-field">
          <label class="cr-field-label" :for="currentPwId">
            Current password <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="currentPwId"
            v-model="currentPassword"
            type="password"
            class="cr-input"
            autocomplete="current-password"
            data-testid="change-pw-current"
          />
        </div>
        <div class="cr-field">
          <label class="cr-field-label" :for="newPwId">
            New password <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="newPwId"
            v-model="newPassword"
            type="password"
            class="cr-input"
            autocomplete="new-password"
            data-testid="change-pw-new"
          />
        </div>
      </form>
      <template #footer>
        <button
          type="button"
          class="cr-btn"
          :disabled="passwordBusy"
          @click="passwordModalOpen = false"
        >
          Cancel
        </button>
        <button
          type="submit"
          form="cr-change-pw-form"
          class="cr-btn cr-btn-danger"
          :disabled="passwordBusy"
          data-testid="change-pw-submit"
        >
          Update password
        </button>
      </template>
    </ModalDialog>

    <ConfirmHost />
    <ToastHost />
  </div>
</template>
