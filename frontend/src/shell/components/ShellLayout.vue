<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useId, watch, watchEffect } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { ApiError, apiClient } from '../api/client'
import { useAuth } from '../auth/store'
import { refreshApprovals } from '../composables/approvals'
import { useConfirm } from '../composables/confirm'
import { installJobTracking } from '../composables/jobs'
import { useToasts } from '../composables/toasts'
import { t } from '../i18n/strings'
import { buildCrumbs, buildDocumentTitle, readPageObject } from '../navigation/breadcrumbs'
import { buildRail, findActiveRailItem } from '../navigation/rail'
import { rememberRecent } from '../navigation/recent'
import type { FeatureModule } from '../registry'
import CommandPalette from './CommandPalette.vue'
import ConfirmHost from './ConfirmHost.vue'
import ErrorBanner from './ErrorBanner.vue'
import Icon from './Icon.vue'
import ModalDialog from './ModalDialog.vue'
import ToastHost from './ToastHost.vue'
import AppRail from './shell/AppRail.vue'
import ApprovalsInbox from './shell/ApprovalsInbox.vue'
import Breadcrumbs from './shell/Breadcrumbs.vue'
import HelpMenu from './shell/HelpMenu.vue'
import JobsTray from './shell/JobsTray.vue'
import UserMenu from './shell/UserMenu.vue'

/**
 * AppShell (UX-AUDIT §6.1, §8.2, Direction C): 48 px top bar, Rail v2, one scrolling main
 * region. The window never scrolls (UX-001).
 */
const props = defineProps<{
  features: readonly FeatureModule[]
}>()

const auth = useAuth()
const route = useRoute()
const router = useRouter()
const { confirm } = useConfirm()
const toasts = useToasts()

installJobTracking()

const RAIL_KEY = 'cyberrange.rail'
function readRailCollapsed(): boolean {
  try {
    return window.localStorage.getItem(RAIL_KEY) === 'collapsed'
  } catch {
    return false
  }
}
const railPreferenceCollapsed = ref(typeof window === 'undefined' ? false : readRailCollapsed())
const narrowViewport = ref(false)
const narrowExpanded = ref(false)
let narrowQuery: MediaQueryList | null = null
function onNarrowChange(event: MediaQueryListEvent | MediaQueryList) {
  narrowViewport.value = event.matches
  if (!event.matches) narrowExpanded.value = false
}
// Canvas routes (designer) show the icon rail to give the canvas room (export 06).
const canvasRailExpanded = ref(false)
const railCollapsed = computed(() => {
  if (narrowViewport.value) return !narrowExpanded.value
  if (route.meta?.fullBleed) return !canvasRailExpanded.value
  return railPreferenceCollapsed.value
})
function toggleRail() {
  if (narrowViewport.value) {
    narrowExpanded.value = !narrowExpanded.value
    return
  }
  if (route.meta?.fullBleed) {
    canvasRailExpanded.value = !canvasRailExpanded.value
    return
  }
  railPreferenceCollapsed.value = !railPreferenceCollapsed.value
  try {
    window.localStorage.setItem(RAIL_KEY, railPreferenceCollapsed.value ? 'collapsed' : 'expanded')
  } catch {
    /* restricted storage */
  }
}

const signingOut = ref(false)
const passwordModalOpen = ref(false)
const paletteOpen = ref(false)
const currentPassword = ref('')
const newPassword = ref('')
const passwordBusy = ref(false)
const passwordError = ref<ApiError | { code: string; message: string } | null>(null)

const currentPwId = `cr-pw-cur-${useId()}`
const newPwId = `cr-pw-new-${useId()}`
const tenantSelectId = `cr-tenant-sel-${useId()}`

const railGroups = computed(() =>
  buildRail(props.features, (perms, mode) => auth.hasPermissions(perms, mode), {
    homeFallback: '/welcome',
  }),
)
const activeRailItem = computed(() => findActiveRailItem(railGroups.value, route.path))

const crumbInput = computed(() => {
  const queryTab = typeof route.query.tab === 'string' ? route.query.tab : null
  const metaTitle = route.meta?.title
  return {
    path: route.path,
    hasParams: Object.keys(route.params).length > 0,
    routeTitle: typeof metaTitle === 'string' && metaTitle ? metaTitle : null,
    queryTab,
    active: activeRailItem.value,
    groups: railGroups.value,
    object: readPageObject(),
  }
})
const crumbs = computed(() => buildCrumbs(crumbInput.value))

watchEffect(() => {
  if (typeof document === 'undefined') return
  const title = buildDocumentTitle(crumbInput.value)
  document.title = title
  const current = crumbs.value[crumbs.value.length - 1]
  if (current) rememberRecent({ path: route.path, title: current.label })
})

const isFullBleed = computed(() => Boolean(route.meta?.fullBleed))
const tenants = computed(() => auth.state.user?.tenants ?? [])

async function onTenantSwitch(event: Event) {
  const next = (event.target as HTMLSelectElement).value
  if (!next || next === auth.state.activeTenant) return
  await auth.setActiveTenant(next)
  toasts.info(`Switched active tenant to ${next}.`)
  void refreshApprovals()
  // Object pages belong to one tenant: return to their list (§6.1, invariant 16).
  const listTarget = activeRailItem.value?.to
  if (listTarget && Object.keys(route.params).length > 0 && route.path !== listTarget) {
    await router.push(listTarget)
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

const isMac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform)

function onGlobalKeydown(event: KeyboardEvent) {
  if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    paletteOpen.value = !paletteOpen.value
  }
}

onMounted(() => {
  window.addEventListener('keydown', onGlobalKeydown)
  if (typeof window.matchMedia === 'function') {
    narrowQuery = window.matchMedia('(max-width: 1279px)')
    onNarrowChange(narrowQuery)
    narrowQuery.addEventListener('change', onNarrowChange)
  }
  void refreshApprovals()
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onGlobalKeydown)
  narrowQuery?.removeEventListener('change', onNarrowChange)
})

watch(
  () => auth.state.activeTenant,
  () => void refreshApprovals(),
)
</script>

<template>
  <div
    class="cr-shell"
    :class="{ 'is-rail-collapsed': railCollapsed, 'is-canvas': isFullBleed }"
    data-testid="shell-layout"
  >
    <a href="#main-workspace" class="cr-skip-link" data-testid="skip-to-main">
      {{ t('app.skipToMain') }}
    </a>

    <header class="cr-topbar" data-testid="shell-topbar">
      <RouterLink to="/" class="cr-topbar-brand" aria-label="AutoInfra home" data-testid="shell-brand">
        <span class="cr-brand-mark" aria-hidden="true"><Icon name="brand" :size="16" /></span>
        <span v-if="!railCollapsed" class="cr-brand-title">AutoInfra</span>
      </RouterLink>

      <div v-if="auth.state.user" class="cr-tenant-switcher" data-testid="shell-tenant-badge">
        <Icon name="building" :size="16" />
        <template v-if="tenants.length > 1">
          <label :for="tenantSelectId" class="cr-sr-only">{{ t('topbar.tenant') }}</label>
          <select
            :id="tenantSelectId"
            class="cr-tenant-select"
            :value="auth.state.activeTenant ?? ''"
            data-testid="shell-tenant-select"
            @change="onTenantSwitch"
          >
            <option v-for="ten in tenants" :key="ten" :value="ten">{{ ten }}</option>
          </select>
          <Icon class="cr-tenant-caret" name="chevron-down" :size="14" />
        </template>
        <span v-else class="cr-tenant-static">
          <span class="cr-sr-only">{{ t('topbar.tenant') }}: </span>{{ auth.state.activeTenant ?? 'platform' }}
        </span>
      </div>

      <div class="cr-topbar-crumbs">
        <Breadcrumbs :crumbs="crumbs" />
      </div>

      <div class="cr-topbar-actions">
        <button
          type="button"
          class="cr-topbar-search"
          aria-haspopup="dialog"
          :aria-keyshortcuts="isMac ? 'Meta+K' : 'Control+K'"
          data-testid="shell-search"
          @click="paletteOpen = true"
        >
          <Icon name="search" :size="16" />
          <span class="cr-topbar-search-label">Search or jump to…</span>
          <kbd class="cr-kbd" aria-hidden="true">{{ isMac ? '⌘K' : 'Ctrl K' }}</kbd>
        </button>
        <JobsTray />
        <ApprovalsInbox />
        <HelpMenu />
        <UserMenu :signing-out="signingOut" @change-password="openPasswordModal" @sign-out="onSignOut" />
      </div>
    </header>

    <AppRail
      :groups="railGroups"
      :active="activeRailItem"
      :collapsed="railCollapsed"
      @toggle-collapsed="toggleRail"
    />

    <main
      id="main-workspace"
      class="cr-workspace-main"
      :class="{ 'full-bleed': isFullBleed }"
      tabindex="-1"
      data-testid="shell-main"
    >
      <slot />
    </main>

    <ModalDialog
      :open="passwordModalOpen"
      title="Change password"
      test-id="change-password-dialog"
      @close="passwordModalOpen = false"
    >
      <ErrorBanner
        v-if="passwordError"
        :error="passwordError"
        style="margin-bottom: 12px"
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
          <p class="cr-field-desc">Changing it signs you out everywhere.</p>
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
          class="cr-btn cr-btn-primary"
          :disabled="passwordBusy"
          data-testid="change-pw-submit"
        >
          Update password
        </button>
      </template>
    </ModalDialog>

    <CommandPalette
      :open="paletteOpen"
      :rail="railGroups"
      @close="paletteOpen = false"
      @change-password="openPasswordModal"
    />
    <ConfirmHost />
    <ToastHost />
  </div>
</template>
