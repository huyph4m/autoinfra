<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
import { RouterLink } from 'vue-router'
import {
  ApiError,
  type DataTableColumn,
  DataTable,
  ErrorBanner,
  ModalDialog,
  ShellIcon,
  SlideDrawer,
  StatusBadge,
  useAuth,
  useConfirm,
  useToasts,
} from '../../../shell'
import { adminApi } from '../api'
import AdminSubnav from '../components/AdminSubnav.vue'
import type { AdminScopeMode, IssuedTokenView, UserSessionView, UserView } from '../types'
import { formatTimestamp, isSoleActivePlatformAdmin, parseCommaList } from '../utils'

const auth = useAuth()
const { confirm } = useConfirm()
const toasts = useToasts()

const statusFilterId = `cr-users-status-${useId()}`
const scopeSelectId = `cr-users-scope-${useId()}`
const invLoginId = `cr-inv-login-${useId()}`
const invNameId = `cr-inv-name-${useId()}`
const invEmailId = `cr-inv-email-${useId()}`
const invTenantsId = `cr-inv-tenants-${useId()}`
const invAdminId = `cr-inv-admin-${useId()}`
const editNameId = `cr-edit-name-${useId()}`
const editEmailId = `cr-edit-email-${useId()}`
const editTenantsId = `cr-edit-tenants-${useId()}`
const editAdminId = `cr-edit-admin-${useId()}`

const scopeMode = ref<AdminScopeMode>(auth.isPlatformAdmin.value ? 'platform' : 'tenant')
const search = ref('')
const statusFilter = ref('')
const sort = ref('login')
const limit = ref(25)
const offset = ref(0)

const users = ref<UserView[]>([])
const total = ref(0)
const loading = ref(false)
const pageError = ref<ApiError | Error | null>(null)
const actionError = ref<ApiError | { code: string; message: string } | null>(null)

// Invite modal state
const inviteOpen = ref(false)
const inviteLogin = ref('')
const inviteDisplayName = ref('')
const inviteEmail = ref('')
const inviteTenantsRaw = ref(auth.state.activeTenant ?? 'acme')
const invitePlatformAdmin = ref(false)
const inviteBusy = ref(false)
const inviteError = ref<ApiError | { code: string; message: string } | null>(null)

// One-time token reveal modal (shown once for invitation or reset)
const issuedTokenModal = ref<{
  open: boolean
  userLogin: string
  issued: IssuedTokenView | null
}>({
  open: false,
  userLogin: '',
  issued: null,
})

// Edit user modal state
const editTarget = ref<UserView | null>(null)
const editDisplayName = ref('')
const editEmail = ref('')
const editTenantsRaw = ref('')
const editPlatformAdmin = ref(false)
const editBusy = ref(false)
const editError = ref<ApiError | { code: string; message: string } | null>(null)

// Sessions drawer state
const sessionsUser = ref<UserView | null>(null)
const sessions = ref<UserSessionView[]>([])
const sessionsLoading = ref(false)
const sessionsError = ref<ApiError | Error | null>(null)

const columns: DataTableColumn<UserView>[] = [
  { key: 'login', label: 'Login', sortable: true },
  { key: 'display_name', label: 'Display Name', sortable: true },
  { key: 'status', label: 'Status', sortable: true },
  { key: 'tenants', label: 'Tenants' },
  { key: 'last_activity_at', label: 'Last Activity', sortable: true },
]

const effectiveScopeForUserOps = computed<AdminScopeMode>(() =>
  auth.isPlatformAdmin.value ? scopeMode.value : 'tenant',
)

async function loadUsers() {
  loading.value = true
  pageError.value = null
  try {
    const res = await adminApi.listUsers({
      scope: effectiveScopeForUserOps.value,
      q: search.value || undefined,
      status: statusFilter.value || undefined,
      sort: sort.value || undefined,
      limit: limit.value,
      offset: offset.value,
    })
    users.value = res.items
    total.value = res.total
  } catch (err) {
    pageError.value = err instanceof Error ? err : new Error(String(err))
  } finally {
    loading.value = false
  }
}

watch(
  () => auth.state.activeTenant,
  () => {
    offset.value = 0
    void loadUsers()
  },
)

onMounted(() => {
  void loadUsers()
})

function openInviteModal() {
  inviteLogin.value = ''
  inviteDisplayName.value = ''
  inviteEmail.value = ''
  inviteTenantsRaw.value = auth.state.activeTenant ?? 'acme'
  invitePlatformAdmin.value = false
  inviteError.value = null
  inviteOpen.value = true
}

async function submitInvite() {
  const login = inviteLogin.value.trim()
  const displayName = inviteDisplayName.value.trim()
  if (!login || !displayName) {
    inviteError.value = {
      code: 'validation_error',
      message: 'Login and display name are required.',
    }
    return
  }
  const tenants = parseCommaList(inviteTenantsRaw.value)
  if (effectiveScopeForUserOps.value === 'platform' && tenants.length === 0) {
    inviteError.value = {
      code: 'tenants_required',
      message: 'Specify at least one tenant when inviting at platform scope.',
    }
    return
  }

  inviteBusy.value = true
  inviteError.value = null
  try {
    const created = await adminApi.inviteUser(
      {
        login,
        display_name: displayName,
        email: inviteEmail.value.trim() || null,
        tenants: tenants.length > 0 ? tenants : undefined,
        platform_admin: auth.isPlatformAdmin.value ? invitePlatformAdmin.value : false,
      },
      effectiveScopeForUserOps.value,
    )
    inviteOpen.value = false
    issuedTokenModal.value = {
      open: true,
      userLogin: created.user.login,
      issued: created.invitation,
    }
    toasts.success(`Invited user ${created.user.login}.`)
    await loadUsers()
  } catch (err) {
    inviteError.value =
      err instanceof ApiError
        ? err
        : { code: 'invite_failed', message: err instanceof Error ? err.message : 'Invite failed.' }
  } finally {
    inviteBusy.value = false
  }
}

function openEditModal(user: UserView) {
  editTarget.value = user
  editDisplayName.value = user.display_name
  editEmail.value = user.email ?? ''
  editTenantsRaw.value = user.tenants.join(', ')
  editPlatformAdmin.value = user.platform_admin
  editError.value = null
}

async function submitEdit() {
  const target = editTarget.value
  if (!target) return
  const displayName = editDisplayName.value.trim()
  if (!displayName) {
    editError.value = { code: 'validation_error', message: 'Display name cannot be empty.' }
    return
  }

  const demotingAdmin = target.platform_admin && !editPlatformAdmin.value
  if (demotingAdmin) {
    const decision = await confirm({
      title: `Remove platform administrator rights from ${target.login}?`,
      message:
        'Removing platform administrator privileges restricts this account to explicit tenant assignments.',
      confirmLabel: 'Remove platform admin',
      tone: 'danger',
    })
    if (!decision.confirmed) return
  }

  editBusy.value = true
  editError.value = null
  try {
    const usePlatform = auth.isPlatformAdmin.value
    const nextTenants = parseCommaList(editTenantsRaw.value)
    await adminApi.updateUser(
      target.id,
      {
        display_name: displayName,
        email: editEmail.value.trim() || null,
        ...(usePlatform && nextTenants.length > 0 ? { tenants: nextTenants } : {}),
        ...(usePlatform && editPlatformAdmin.value !== target.platform_admin
          ? { platform_admin: editPlatformAdmin.value }
          : {}),
      },
      usePlatform ? 'platform' : 'tenant',
    )
    editTarget.value = null
    toasts.success(`Updated user ${target.login}.`)
    await loadUsers()
  } catch (err) {
    editError.value =
      err instanceof ApiError
        ? err
        : { code: 'update_failed', message: err instanceof Error ? err.message : 'Update failed.' }
  } finally {
    editBusy.value = false
  }
}

async function onToggleStatus(user: UserView) {
  actionError.value = null
  const isDisabling = user.status !== 'disabled'
  const decision = await confirm({
    title: isDisabling ? `Disable user ${user.login}?` : `Enable user ${user.login}?`,
    message: isDisabling
      ? `Disabling ${user.display_name} (${user.login}) immediately terminates all active sessions and prevents sign-in.`
      : `Enabling ${user.display_name} (${user.login}) clears lockouts and restores sign-in access.`,
    confirmLabel: isDisabling ? 'Disable user' : 'Enable user',
    tone: isDisabling ? 'danger' : 'primary',
  })
  if (!decision.confirmed) return

  const callScope: AdminScopeMode = auth.isPlatformAdmin.value ? 'platform' : 'tenant'
  try {
    if (isDisabling) {
      await adminApi.disableUser(user.id, callScope)
      toasts.success(`Disabled user ${user.login}.`)
    } else {
      await adminApi.enableUser(user.id, callScope)
      toasts.success(`Enabled user ${user.login}.`)
    }
    await loadUsers()
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'status_change_failed', message: err instanceof Error ? err.message : String(err) }
  }
}

async function onResetCredentials(user: UserView) {
  actionError.value = null
  const decision = await confirm({
    title: `Issue one-time credential reset token for ${user.login}?`,
    message:
      'A single-use credential token will be generated and displayed once. Existing sessions will end when the new password is set.',
    confirmLabel: 'Issue reset token',
    tone: 'danger',
  })
  if (!decision.confirmed) return

  const callScope: AdminScopeMode = auth.isPlatformAdmin.value ? 'platform' : 'tenant'
  try {
    const issued = await adminApi.resetCredentials(user.id, callScope)
    issuedTokenModal.value = {
      open: true,
      userLogin: user.login,
      issued,
    }
    toasts.success(`Issued one-time ${issued.purpose} token for ${user.login}.`)
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'reset_failed', message: err instanceof Error ? err.message : String(err) }
  }
}

async function openSessionsDrawer(user: UserView) {
  sessionsUser.value = user
  await loadSessions(user)
}

async function loadSessions(user: UserView) {
  sessionsLoading.value = true
  sessionsError.value = null
  const callScope: AdminScopeMode = auth.isPlatformAdmin.value ? 'platform' : 'tenant'
  try {
    const res = await adminApi.listUserSessions(user.id, callScope, { limit: 50, offset: 0 })
    sessions.value = res.items
  } catch (err) {
    sessionsError.value = err instanceof Error ? err : new Error(String(err))
  } finally {
    sessionsLoading.value = false
  }
}

async function onRevokeSingleSession(session: UserSessionView) {
  const user = sessionsUser.value
  if (!user) return
  const decision = await confirm({
    title: `Revoke session ${session.id}?`,
    message: `Session ${session.id} for ${user.login} will be invalidated immediately.`,
    confirmLabel: 'Revoke session',
    tone: 'danger',
  })
  if (!decision.confirmed) return

  const callScope: AdminScopeMode = auth.isPlatformAdmin.value ? 'platform' : 'tenant'
  try {
    await adminApi.revokeUserSession(user.id, session.id, callScope)
    toasts.success(`Revoked session ${session.id}.`)
    await loadSessions(user)
  } catch (err) {
    sessionsError.value = err instanceof Error ? err : new Error(String(err))
  }
}

async function onRevokeAllSessions() {
  const user = sessionsUser.value
  if (!user) return
  const decision = await confirm({
    title: `Revoke all sessions for ${user.login}?`,
    message: `Every active browser and API session belonging to ${user.display_name} will be ended immediately.`,
    confirmLabel: 'Revoke all sessions',
    tone: 'danger',
  })
  if (!decision.confirmed) return

  const callScope: AdminScopeMode = auth.isPlatformAdmin.value ? 'platform' : 'tenant'
  try {
    const res = await adminApi.revokeAllUserSessions(user.id, callScope)
    toasts.success(`Revoked ${res.revoked} active session(s) for ${user.login}.`)
    await loadSessions(user)
  } catch (err) {
    sessionsError.value = err instanceof Error ? err : new Error(String(err))
  }
}

async function copyTokenToClipboard(value: string) {
  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard) {
      await navigator.clipboard.writeText(value)
      toasts.info('Copied one-time token to clipboard.')
    }
  } catch {
    /* clipboard may be unavailable in restricted contexts */
  }
}

function closeIssuedTokenModal() {
  issuedTokenModal.value = { open: false, userLogin: '', issued: null }
}
</script>

<template>
  <section data-testid="admin-users-view">
    <AdminSubnav />

    <header class="cr-page-header">
      <div>
        <h1>Users &amp; Sessions</h1>
        <p>
          Invite accounts, manage tenant memberships, rotate credentials, and inspect or revoke active
          sessions.
        </p>
      </div>
      <div style="display: flex; align-items: center; gap: 10px">
        <RouterLink
          to="/accept-invitation"
          class="cr-btn"
          data-testid="users-open-redeem-link"
        >
          <ShellIcon name="key" :size="15" />
          <span>Redeem Token Page</span>
        </RouterLink>
        <button
          type="button"
          class="cr-btn cr-btn-primary"
          data-testid="users-invite-open-btn"
          @click="openInviteModal"
        >
          <ShellIcon name="plus" :size="15" />
          <span>Invite User</span>
        </button>
      </div>
    </header>

    <ErrorBanner
      v-if="actionError"
      :error="actionError"
      dismissible
      style="margin-bottom: 16px"
      @dismiss="actionError = null"
    />

    <DataTable
      :columns="columns"
      :items="users"
      :total="total"
      :limit="limit"
      :offset="offset"
      :sort="sort"
      :search="search"
      :loading="loading"
      :error="pageError"
      search-placeholder="Search login, display name, or email…"
      caption="Platform and tenant users"
      empty-title="No users match the current filter"
      empty-description="Adjust your search query or invite a new user account."
      @update:search="(q) => { search = q; offset = 0; loadUsers() }"
      @update:sort="(s) => { sort = s; offset = 0; loadUsers() }"
      @update:limit="(l) => { limit = l; offset = 0; loadUsers() }"
      @update:offset="(o) => { offset = o; loadUsers() }"
      @retry="loadUsers"
    >
      <template #filters>
        <label :for="statusFilterId" class="cr-inline-filter-label">
          <span>Status</span>
          <select
            :id="statusFilterId"
            v-model="statusFilter"
            class="cr-select cr-select-compact"
            data-testid="users-status-filter"
            @change="() => { offset = 0; loadUsers() }"
          >
            <option value="">All statuses</option>
            <option value="active">Active</option>
            <option value="invited">Invited</option>
            <option value="disabled">Disabled</option>
            <option value="locked">Locked</option>
          </select>
        </label>

        <label
          v-if="auth.isPlatformAdmin.value"
          :for="scopeSelectId"
          class="cr-inline-filter-label"
        >
          <span>Scope</span>
          <select
            :id="scopeSelectId"
            v-model="scopeMode"
            class="cr-select cr-select-compact"
            data-testid="users-scope-select"
            @change="() => { offset = 0; loadUsers() }"
          >
            <option value="platform">Platform (all tenants)</option>
            <option value="tenant">Active tenant ({{ auth.state.activeTenant }})</option>
          </select>
        </label>
      </template>

      <template #cell-login="{ row }">
        <div style="display: flex; flex-direction: column; gap: 3px">
          <div style="display: flex; align-items: center; gap: 6px">
            <strong :data-testid="`user-login-${row.login}`">{{ row.login }}</strong>
            <StatusBadge
              v-if="row.platform_admin"
              status="approved"
              label="Platform Admin"
              :dot="false"
            />
          </div>
          <span v-if="row.email" style="font-size: 12px; color: var(--cr-ink-muted)">
            {{ row.email }}
          </span>
          <span
            v-if="isSoleActivePlatformAdmin(row, users)"
            style="font-size: 11.5px; color: var(--cr-warning-ink); font-weight: 550"
            :data-testid="`sole-admin-note-${row.login}`"
          >
            Protected: sole active platform administrator (cannot be disabled or removed)
          </span>
        </div>
      </template>

      <template #cell-status="{ row }">
        <StatusBadge :status="row.status" />
      </template>

      <template #cell-tenants="{ row }">
        <div style="display: flex; flex-wrap: wrap; gap: 4px">
          <span
            v-for="ten in row.tenants"
            :key="ten"
            class="cr-format-tag"
          >
            {{ ten }}
          </span>
        </div>
      </template>

      <template #cell-last_activity_at="{ row }">
        <div style="display: flex; flex-direction: column; gap: 2px; font-size: 12.5px">
          <span :data-testid="`user-last-activity-${row.login}`">
            {{ formatTimestamp(row.last_activity_at) }}
          </span>
          <span v-if="row.last_sign_in_at" style="color: var(--cr-ink-muted); font-size: 11.5px">
            Signed in: {{ formatTimestamp(row.last_sign_in_at) }}
          </span>
        </div>
      </template>

      <template #row-actions="{ row }">
        <div style="display: inline-flex; flex-wrap: wrap; gap: 6px; justify-content: flex-end">
          <button
            type="button"
            class="cr-btn cr-btn-sm"
            :data-testid="`user-sessions-btn-${row.login}`"
            @click="openSessionsDrawer(row)"
          >
            Sessions
          </button>
          <button
            type="button"
            class="cr-btn cr-btn-sm"
            :data-testid="`user-edit-btn-${row.login}`"
            @click="openEditModal(row)"
          >
            Edit
          </button>
          <button
            v-if="row.status !== 'disabled'"
            type="button"
            class="cr-btn cr-btn-sm"
            :data-testid="`user-reset-btn-${row.login}`"
            @click="onResetCredentials(row)"
          >
            Reset
          </button>
          <button
            type="button"
            class="cr-btn cr-btn-sm"
            :class="row.status === 'disabled' ? 'cr-btn-primary' : 'cr-btn-danger'"
            :data-testid="`user-toggle-status-btn-${row.login}`"
            @click="onToggleStatus(row)"
          >
            {{ row.status === 'disabled' ? 'Enable' : 'Disable' }}
          </button>
        </div>
      </template>
    </DataTable>

    <!-- Invite User Modal -->
    <ModalDialog
      :open="inviteOpen"
      title="Invite User Account"
      test-id="invite-user-dialog"
      @close="inviteOpen = false"
    >
      <ErrorBanner
        v-if="inviteError"
        :error="inviteError"
        dismissible
        style="margin-bottom: 14px"
        @dismiss="inviteError = null"
      />
      <form id="cr-invite-user-form" novalidate @submit.prevent="submitInvite">
        <div class="cr-field">
          <label class="cr-field-label" :for="invLoginId">
            Login username <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="invLoginId"
            v-model="inviteLogin"
            type="text"
            class="cr-input"
            placeholder="e.g. trainee_alex"
            required
            data-testid="invite-login-input"
          />
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="invNameId">
            Display name <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="invNameId"
            v-model="inviteDisplayName"
            type="text"
            class="cr-input"
            placeholder="e.g. Alex Trainee"
            required
            data-testid="invite-display-name-input"
          />
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="invEmailId">Email (optional)</label>
          <input
            :id="invEmailId"
            v-model="inviteEmail"
            type="email"
            class="cr-input"
            placeholder="alex@acme.invalid"
            data-testid="invite-email-input"
          />
        </div>

        <div v-if="auth.isPlatformAdmin.value" class="cr-field">
          <label class="cr-field-label" :for="invTenantsId">
            Tenants (comma-separated) <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="invTenantsId"
            v-model="inviteTenantsRaw"
            type="text"
            class="cr-input"
            placeholder="acme"
            data-testid="invite-tenants-input"
          />
        </div>

        <div v-if="auth.isPlatformAdmin.value" class="cr-field">
          <label class="cr-checkbox-row" :for="invAdminId">
            <input
              :id="invAdminId"
              v-model="invitePlatformAdmin"
              type="checkbox"
              data-testid="invite-platform-admin-checkbox"
            />
            <span>Grant platform administrator flag</span>
          </label>
        </div>
      </form>

      <template #footer>
        <button type="button" class="cr-btn" :disabled="inviteBusy" @click="inviteOpen = false">
          Cancel
        </button>
        <button
          type="submit"
          form="cr-invite-user-form"
          class="cr-btn cr-btn-primary"
          :disabled="inviteBusy"
          data-testid="invite-submit-btn"
        >
          {{ inviteBusy ? 'Inviting…' : 'Send Invitation' }}
        </button>
      </template>
    </ModalDialog>

    <!-- One-Time Token Reveal Modal -->
    <ModalDialog
      :open="issuedTokenModal.open"
      title="One-Time Account Token Issued"
      :close-on-backdrop="false"
      test-id="issued-token-dialog"
      @close="closeIssuedTokenModal"
    >
      <div class="cr-banner cr-banner-warning" style="margin-bottom: 14px">
        <ShellIcon name="warning" :size="18" />
        <span>
          Copy this single-use token now. For security it is shown only once and cannot be retrieved
          again after closing this dialog.
        </span>
      </div>

      <div v-if="issuedTokenModal.issued" style="display: flex; flex-direction: column; gap: 12px">
        <div>
          <div class="cr-field-label">Account</div>
          <div style="font-size: 14px; font-weight: 600">{{ issuedTokenModal.userLogin }}</div>
        </div>

        <div>
          <div class="cr-field-label">Purpose &amp; Expiry</div>
          <div style="font-size: 13px; color: var(--cr-ink-secondary)">
            {{ issuedTokenModal.issued.purpose }} · expires
            {{ formatTimestamp(issuedTokenModal.issued.expires_at) }}
          </div>
        </div>

        <div v-if="issuedTokenModal.issued.token">
          <div class="cr-field-label">One-Time Token</div>
          <div class="cr-token-box">
            <code data-testid="issued-one-time-token">{{ issuedTokenModal.issued.token }}</code>
            <button
              type="button"
              class="cr-btn cr-btn-sm"
              data-testid="copy-issued-token-btn"
              @click="copyTokenToClipboard(issuedTokenModal.issued.token!)"
            >
              Copy token
            </button>
          </div>
        </div>

        <div>
          <div class="cr-field-label">Activation Path</div>
          <code class="cr-format-tag" data-testid="issued-activation-path">/accept-invitation</code>
        </div>
      </div>

      <template #footer>
        <button
          type="button"
          class="cr-btn cr-btn-primary"
          data-testid="issued-token-done-btn"
          @click="closeIssuedTokenModal"
        >
          Done — I have copied the token
        </button>
      </template>
    </ModalDialog>

    <!-- Edit User Modal -->
    <ModalDialog
      :open="Boolean(editTarget)"
      :title="editTarget ? `Edit User: ${editTarget.login}` : 'Edit User'"
      test-id="edit-user-dialog"
      @close="editTarget = null"
    >
      <ErrorBanner
        v-if="editError"
        :error="editError"
        dismissible
        style="margin-bottom: 14px"
        @dismiss="editError = null"
      />
      <form v-if="editTarget" id="cr-edit-user-form" novalidate @submit.prevent="submitEdit">
        <div class="cr-field">
          <label class="cr-field-label" :for="editNameId">
            Display name <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="editNameId"
            v-model="editDisplayName"
            type="text"
            class="cr-input"
            required
            data-testid="edit-user-display-name"
          />
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="editEmailId">Email</label>
          <input
            :id="editEmailId"
            v-model="editEmail"
            type="email"
            class="cr-input"
            data-testid="edit-user-email"
          />
        </div>

        <div v-if="auth.isPlatformAdmin.value" class="cr-field">
          <label class="cr-field-label" :for="editTenantsId">Tenants (comma-separated)</label>
          <input
            :id="editTenantsId"
            v-model="editTenantsRaw"
            type="text"
            class="cr-input"
            data-testid="edit-user-tenants"
          />
        </div>

        <div v-if="auth.isPlatformAdmin.value" class="cr-field">
          <label class="cr-checkbox-row" :for="editAdminId">
            <input
              :id="editAdminId"
              v-model="editPlatformAdmin"
              type="checkbox"
              data-testid="edit-user-platform-admin"
            />
            <span>Platform administrator</span>
          </label>
        </div>
      </form>

      <template #footer>
        <button type="button" class="cr-btn" :disabled="editBusy" @click="editTarget = null">
          Cancel
        </button>
        <button
          type="submit"
          form="cr-edit-user-form"
          class="cr-btn cr-btn-primary"
          :disabled="editBusy"
          data-testid="edit-user-submit-btn"
        >
          {{ editBusy ? 'Saving…' : 'Save Changes' }}
        </button>
      </template>
    </ModalDialog>

    <!-- User Sessions SlideDrawer -->
    <SlideDrawer
      :open="Boolean(sessionsUser)"
      :title="sessionsUser ? `Sessions: ${sessionsUser.display_name}` : 'User Sessions'"
      :subtitle="sessionsUser ? `Account ${sessionsUser.login} (${sessionsUser.id})` : ''"
      test-id="user-sessions-drawer"
      @close="sessionsUser = null"
    >
      <ErrorBanner
        v-if="sessionsError"
        :error="sessionsError"
        style="margin-bottom: 12px"
      />

      <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px">
        <span style="font-size: 13px; color: var(--cr-ink-secondary)">
          {{ sessions.length }} session record(s)
        </span>
        <button
          type="button"
          class="cr-btn cr-btn-sm cr-btn-danger"
          :disabled="sessions.length === 0 || sessions.every((s) => Boolean(s.revoked_at))"
          data-testid="revoke-all-user-sessions-btn"
          @click="onRevokeAllSessions"
        >
          Revoke All Active Sessions
        </button>
      </div>

      <div v-if="sessionsLoading" style="font-size: 13px; color: var(--cr-ink-muted)">
        Loading user sessions…
      </div>
      <div
        v-else-if="sessions.length === 0"
        class="cr-card"
        style="font-size: 13px; color: var(--cr-ink-muted)"
      >
        No sessions recorded for this account.
      </div>
      <div v-else style="display: flex; flex-direction: column; gap: 10px">
        <div
          v-for="sess in sessions"
          :key="sess.id"
          class="cr-card"
          style="padding: 12px 14px"
          :data-testid="`user-session-card-${sess.id}`"
        >
          <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px">
            <code class="cr-format-tag">{{ sess.id }}</code>
            <StatusBadge
              :status="sess.revoked_at ? 'revoked' : 'active'"
              :label="sess.revoked_at ? 'Revoked' : 'Active'"
            />
          </div>
          <div style="margin-top: 8px; font-size: 12px; color: var(--cr-ink-secondary); display: grid; gap: 3px">
            <div>Created: {{ formatTimestamp(sess.created_at) }}</div>
            <div>Last active: {{ formatTimestamp(sess.last_active_at) }}</div>
            <div>Expires: {{ formatTimestamp(sess.absolute_expires_at) }}</div>
            <div v-if="sess.revoked_at">Revoked: {{ formatTimestamp(sess.revoked_at) }}</div>
          </div>
          <div v-if="!sess.revoked_at" style="margin-top: 10px; display: flex; justify-content: flex-end">
            <button
              type="button"
              class="cr-btn cr-btn-sm cr-btn-danger"
              :data-testid="`revoke-user-session-btn-${sess.id}`"
              @click="onRevokeSingleSession(sess)"
            >
              Revoke Session
            </button>
          </div>
        </div>
      </div>
    </SlideDrawer>
  </section>
</template>

<style scoped>
.cr-inline-filter-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--cr-ink-secondary);
}

.cr-select-compact {
  width: auto;
  padding: 5px 8px;
  font-size: 12.5px;
}

.cr-token-box {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border-radius: var(--cr-radius-sm);
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border-strong);
  font-family: var(--cr-mono);
  font-size: 12.5px;
  word-break: break-all;
}
:deep(.cr-table-footer label) {
  color: var(--cr-ink-secondary);
}

:deep(.cr-table-footer select) {
  background: var(--cr-surface);
  color: var(--cr-ink);
  border: 1px solid var(--cr-border-strong);
}
</style>
