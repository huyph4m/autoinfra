<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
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
import type {
  AssignmentScope,
  AssignmentView,
  EffectiveWithProjectsResponse,
  PermissionAreaView,
  RoleView,
  UserView,
} from '../types'
import {
  explainPermissionChoice,
  formatTimestamp,
  isSoleActivePlatformAdmin,
} from '../utils'

const auth = useAuth()
const { confirm } = useConfirm()
const toasts = useToasts()

const roleKindFilterId = `cr-role-kind-${useId()}`
const roleIdInputId = `cr-role-id-${useId()}`
const roleDescInputId = `cr-role-desc-${useId()}`
const catalogFilterId = `cr-cat-filter-${useId()}`
const assignUserId = `cr-assign-user-${useId()}`
const assignRoleId = `cr-assign-role-${useId()}`
const assignScopeId = `cr-assign-scope-${useId()}`
const assignTenantId = `cr-assign-tenant-${useId()}`
const assignProjectId = `cr-assign-project-${useId()}`
const assignStatusFilterId = `cr-assign-status-${useId()}`
const inspectUserId = `cr-eff-user-${useId()}`

type ActiveSection = 'roles' | 'assignments' | 'catalog' | 'effective'
const activeSection = ref<ActiveSection>('roles')

const canManageRoles = computed(() => auth.hasPermission('role.manage'))
const canAssignRoles = computed(() => auth.hasPermission('role.assign'))
const canManageUsers = computed(() => auth.hasPermission('user.manage'))

// Shared catalog + actor held outright permissions
const catalogAreas = ref<PermissionAreaView[]>([])
const actorOutrightPermissions = ref<Set<string>>(new Set(auth.state.permissions))
const catalogSearch = ref('')

// Roles state
const roles = ref<RoleView[]>([])
const rolesTotal = ref(0)
const rolesSearch = ref('')
const roleKindFilter = ref('')
const rolesLoading = ref(false)
const rolesError = ref<ApiError | Error | null>(null)
const actionError = ref<ApiError | { code: string; message: string } | null>(null)

// Role inspector drawer
const inspectedRole = ref<RoleView | null>(null)
const roleVersions = ref<RoleView[]>([])

// Custom role editor modal
const editorOpen = ref(false)
const editingRole = ref<RoleView | null>(null)
const formRoleId = ref('')
const formRoleDesc = ref('')
const formSelectedPerms = ref<Set<string>>(new Set())
const editorBusy = ref(false)
const editorError = ref<ApiError | { code: string; message: string } | null>(null)

// Assignments + Platform Administrators state
const assignments = ref<AssignmentView[]>([])
const assignmentsTotal = ref(0)
const assignmentsSearch = ref('')
const assignmentStatusFilter = ref<'active' | 'revoked' | 'all'>('active')
const assignmentsLoading = ref(false)
const assignmentsError = ref<ApiError | Error | null>(null)

const knownUsers = ref<UserView[]>([])
const platformAdmins = computed(() => knownUsers.value.filter((u) => u.platform_admin))

// Assign role modal
const assignOpen = ref(false)
const assignUserValue = ref('')
const assignRoleValue = ref('')
const assignScopeValue = ref<AssignmentScope>('tenant')
const assignTenantValue = ref(auth.state.activeTenant ?? '')
const assignProjectValue = ref('')
const assignBusy = ref(false)
const assignError = ref<ApiError | { code: string; message: string } | null>(null)

// Effective permissions inspector
const effectiveTargetUserId = ref(auth.state.user?.id ?? '')
const effectiveReport = ref<EffectiveWithProjectsResponse | null>(null)
const effectiveLoading = ref(false)
const effectiveError = ref<ApiError | Error | null>(null)

const roleColumns: DataTableColumn<RoleView>[] = [
  { key: 'id', label: 'Role ID', sortable: true },
  { key: 'kind', label: 'Kind', sortable: true },
  { key: 'permissions', label: 'Permissions' },
  { key: 'version', label: 'Version', sortable: true },
]

const assignmentColumns: DataTableColumn<AssignmentView>[] = [
  { key: 'user_id', label: 'User', sortable: true },
  { key: 'role', label: 'Role', sortable: true },
  { key: 'scope', label: 'Scope', sortable: true },
  { key: 'active', label: 'Status' },
  { key: 'created_at', label: 'Assigned At', sortable: true },
]

const assignableRoles = computed(() =>
  roles.value.filter((r) => r.id !== 'platform_admin'),
)

const filteredCatalogAreas = computed(() => {
  const needle = catalogSearch.value.trim().toLowerCase()
  if (!needle) return catalogAreas.value
  return catalogAreas.value
    .map((a) => ({
      area: a.area,
      permissions: a.permissions.filter(
        (p) =>
          p.id.toLowerCase().includes(needle) ||
          p.description.toLowerCase().includes(needle) ||
          a.area.toLowerCase().includes(needle),
      ),
    }))
    .filter((a) => a.permissions.length > 0)
})

const userById = computed(() => {
  const map = new Map<string, UserView>()
  for (const u of knownUsers.value) map.set(u.id, u)
  return map
})

function formatUserLabel(userId: string): string {
  const u = userById.value.get(userId)
  return u ? `${u.display_name} (${u.login})` : userId
}

async function loadCatalogAndActorPermissions() {
  const [cat, myEff] = await Promise.all([
    adminApi.getPermissionCatalog(),
    adminApi.getMyEffectivePermissions(),
  ])
  catalogAreas.value = cat.areas
  const outright = new Set<string>()
  for (const item of myEff.permissions) {
    if (!item.conditional) outright.add(item.permission)
  }
  actorOutrightPermissions.value = outright
}

async function loadRoles() {
  rolesLoading.value = true
  rolesError.value = null
  try {
    const res = await adminApi.listRoles({
      q: rolesSearch.value || undefined,
      kind: roleKindFilter.value || undefined,
      limit: 100,
      offset: 0,
    })
    roles.value = res.items
    rolesTotal.value = res.total
  } catch (err) {
    rolesError.value = err instanceof Error ? err : new Error(String(err))
  } finally {
    rolesLoading.value = false
  }
}

async function loadAssignments() {
  assignmentsLoading.value = true
  assignmentsError.value = null
  try {
    const res = await adminApi.listAssignments({
      q: assignmentsSearch.value || undefined,
      status: assignmentStatusFilter.value,
      scope: auth.isPlatformAdmin.value ? 'platform' : 'tenant',
      limit: 100,
      offset: 0,
    })
    assignments.value = res.items
    assignmentsTotal.value = res.total
  } catch (err) {
    assignmentsError.value = err instanceof Error ? err : new Error(String(err))
  } finally {
    assignmentsLoading.value = false
  }
}

async function loadKnownUsers() {
  if (!canManageUsers.value) return
  try {
    const res = await adminApi.listUsers({
      scope: auth.isPlatformAdmin.value ? 'platform' : 'tenant',
      limit: 200,
      offset: 0,
    })
    knownUsers.value = res.items
  } catch {
    /* caller may hold role.view without user.manage */
  }
}

async function loadEffectiveForTarget() {
  const uid = effectiveTargetUserId.value.trim()
  if (!uid) return
  effectiveLoading.value = true
  effectiveError.value = null
  try {
    if (uid === auth.state.user?.id) {
      effectiveReport.value = await adminApi.getMyEffectivePermissions()
    } else {
      effectiveReport.value = await adminApi.getUserEffectivePermissions(uid)
    }
  } catch (err) {
    effectiveReport.value = null
    effectiveError.value = err instanceof Error ? err : new Error(String(err))
  } finally {
    effectiveLoading.value = false
  }
}

async function initializeAll() {
  try {
    await Promise.all([
      loadCatalogAndActorPermissions(),
      loadRoles(),
      loadAssignments(),
      loadKnownUsers(),
    ])
    if (effectiveTargetUserId.value) {
      await loadEffectiveForTarget()
    }
  } catch (err) {
    rolesError.value = err instanceof Error ? err : new Error(String(err))
  }
}

watch(
  () => auth.state.activeTenant,
  () => {
    assignTenantValue.value = auth.state.activeTenant ?? ''
    void initializeAll()
  },
)

onMounted(() => {
  void initializeAll()
})

function openCreateRoleModal() {
  editingRole.value = null
  formRoleId.value = ''
  formRoleDesc.value = ''
  formSelectedPerms.value = new Set()
  editorError.value = null
  editorOpen.value = true
}

function openEditRoleModal(role: RoleView) {
  if (!role.editable) return
  editingRole.value = role
  formRoleId.value = role.id
  formRoleDesc.value = role.description
  formSelectedPerms.value = new Set(role.permissions)
  editorError.value = null
  editorOpen.value = true
}

function togglePermissionInEditor(permId: string, selectable: boolean) {
  if (!selectable) return
  const next = new Set(formSelectedPerms.value)
  if (next.has(permId)) next.delete(permId)
  else next.add(permId)
  formSelectedPerms.value = next
}

async function submitRoleEditor() {
  const roleId = formRoleId.value.trim()
  const perms = Array.from(formSelectedPerms.value).sort()
  if (!roleId) {
    editorError.value = { code: 'role_invalid', message: 'Enter a valid custom role identifier.' }
    return
  }
  if (perms.length === 0) {
    editorError.value = {
      code: 'role_empty',
      message: 'Select at least one catalog permission that you hold.',
    }
    return
  }

  editorBusy.value = true
  editorError.value = null
  try {
    if (editingRole.value) {
      await adminApi.updateRole(editingRole.value.id, {
        description: formRoleDesc.value.trim(),
        permissions: perms,
        expected_version: editingRole.value.version ?? undefined,
      })
      toasts.success(`Updated custom role ${editingRole.value.id}.`)
    } else {
      await adminApi.createRole({
        id: roleId,
        description: formRoleDesc.value.trim(),
        permissions: perms,
      })
      toasts.success(`Created custom role ${roleId}.`)
    }
    editorOpen.value = false
    await loadRoles()
  } catch (err) {
    editorError.value =
      err instanceof ApiError
        ? err
        : { code: 'role_save_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    editorBusy.value = false
  }
}

async function onDeleteCustomRole(role: RoleView) {
  if (!role.editable) return
  actionError.value = null
  const decision = await confirm({
    title: `Delete custom role "${role.id}"?`,
    message: `Deleting custom role "${role.id}" succeeds only while no active assignments reference it.`,
    confirmLabel: 'Delete role',
    tone: 'danger',
  })
  if (!decision.confirmed) return

  try {
    await adminApi.deleteRole(role.id)
    toasts.success(`Deleted custom role ${role.id}.`)
    await loadRoles()
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'role_delete_failed', message: err instanceof Error ? err.message : String(err) }
  }
}

async function openRoleInspector(role: RoleView) {
  inspectedRole.value = role
  roleVersions.value = []
  if (role.kind === 'custom') {
    try {
      const vers = await adminApi.listRoleVersions(role.id)
      roleVersions.value = vers.items
    } catch {
      roleVersions.value = []
    }
  }
}

function openAssignModal() {
  assignUserValue.value = knownUsers.value[0]?.id ?? ''
  assignRoleValue.value = assignableRoles.value[0]?.id ?? 'viewer'
  assignScopeValue.value = 'tenant'
  assignTenantValue.value = auth.state.activeTenant ?? 'acme'
  assignProjectValue.value = ''
  assignError.value = null
  assignOpen.value = true
}

async function submitAssignRole() {
  const uid = assignUserValue.value.trim()
  const role = assignRoleValue.value.trim()
  if (!uid || !role) {
    assignError.value = { code: 'validation_error', message: 'Select both a user and a role.' }
    return
  }
  if (assignScopeValue.value === 'project' && !assignProjectValue.value.trim()) {
    assignError.value = {
      code: 'scope_invalid',
      message: 'Project scope requires a project identifier.',
    }
    return
  }

  assignBusy.value = true
  assignError.value = null
  const usePlatformQuery =
    auth.isPlatformAdmin.value &&
    (assignScopeValue.value === 'platform' ||
      (assignTenantValue.value.trim() !== '' &&
        assignTenantValue.value.trim() !== auth.state.activeTenant))

  try {
    await adminApi.createAssignment(
      {
        user_id: uid,
        role,
        scope: assignScopeValue.value,
        tenant:
          assignScopeValue.value === 'platform'
            ? null
            : assignTenantValue.value.trim() || auth.state.activeTenant,
        project: assignScopeValue.value === 'project' ? assignProjectValue.value.trim() : null,
      },
      usePlatformQuery ? 'platform' : 'tenant',
    )
    assignOpen.value = false
    toasts.success(`Assigned role ${role} to ${formatUserLabel(uid)}.`)
    await loadAssignments()
    if (effectiveTargetUserId.value === uid) {
      await loadEffectiveForTarget()
    }
  } catch (err) {
    assignError.value =
      err instanceof ApiError
        ? err
        : { code: 'assign_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    assignBusy.value = false
  }
}

async function onRevokeAssignment(assignment: AssignmentView) {
  actionError.value = null
  const decision = await confirm({
    title: `Revoke role assignment "${assignment.role}"?`,
    message: `Revoking ${assignment.role} (${assignment.scope} scope) from ${formatUserLabel(assignment.user_id)} takes effect on the very next request.`,
    confirmLabel: 'Revoke assignment',
    tone: 'danger',
  })
  if (!decision.confirmed) return

  const callScope = auth.isPlatformAdmin.value ? 'platform' : 'tenant'
  try {
    await adminApi.revokeAssignment(assignment.id, callScope)
    toasts.success(`Revoked assignment ${assignment.id}.`)
    await loadAssignments()
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'revoke_failed', message: err instanceof Error ? err.message : String(err) }
  }
}

async function onRemovePlatformAdmin(adminUser: UserView) {
  actionError.value = null
  const decision = await confirm({
    title: `Remove platform administrator "${adminUser.login}"?`,
    message: `Attempt to remove platform administrator status from ${adminUser.display_name} (${adminUser.login}). The platform refuses removing the last active platform administrator.`,
    confirmLabel: 'Remove platform admin',
    tone: 'danger',
  })
  if (!decision.confirmed) return

  try {
    await adminApi.updateUser(adminUser.id, { platform_admin: false }, 'platform')
    toasts.success(`Removed platform administrator flag from ${adminUser.login}.`)
    await loadKnownUsers()
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : {
            code: 'last_platform_admin',
            message: err instanceof Error ? err.message : String(err),
          }
  }
}
</script>

<template>
  <section data-testid="admin-roles-view">
    <AdminSubnav />

    <header class="cr-page-header">
      <div>
        <h1>Roles &amp; Permission Catalog</h1>
        <p>
          Inspect built-in roles, compose custom roles without privilege escalation, manage scoped
          assignments, and explain effective permissions.
        </p>
      </div>
      <div style="display: flex; gap: 8px">
        <button
          v-if="canAssignRoles"
          type="button"
          class="cr-btn"
          data-testid="roles-open-assign-btn"
          @click="openAssignModal"
        >
          <ShellIcon name="users" :size="15" />
          <span>Assign Role</span>
        </button>
        <button
          v-if="canManageRoles"
          type="button"
          class="cr-btn cr-btn-primary"
          data-testid="roles-open-create-btn"
          @click="openCreateRoleModal"
        >
          <ShellIcon name="plus" :size="15" />
          <span>New Custom Role</span>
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

    <!-- Section switcher -->
    <div role="tablist" aria-label="Role management views" class="cr-section-tabs">
      <button
        type="button"
        role="tab"
        :aria-selected="activeSection === 'roles'"
        class="cr-section-tab"
        :class="{ active: activeSection === 'roles' }"
        data-testid="roles-section-roles"
        @click="activeSection = 'roles'"
      >
        Roles ({{ rolesTotal }})
      </button>
      <button
        type="button"
        role="tab"
        :aria-selected="activeSection === 'assignments'"
        class="cr-section-tab"
        :class="{ active: activeSection === 'assignments' }"
        data-testid="roles-section-assignments"
        @click="activeSection = 'assignments'"
      >
        Scoped Assignments ({{ assignmentsTotal }})
      </button>
      <button
        type="button"
        role="tab"
        :aria-selected="activeSection === 'effective'"
        class="cr-section-tab"
        :class="{ active: activeSection === 'effective' }"
        data-testid="roles-section-effective"
        @click="activeSection = 'effective'"
      >
        Effective Permissions Inspector
      </button>
      <button
        type="button"
        role="tab"
        :aria-selected="activeSection === 'catalog'"
        class="cr-section-tab"
        :class="{ active: activeSection === 'catalog' }"
        data-testid="roles-section-catalog"
        @click="activeSection = 'catalog'"
      >
        Permission Catalog
      </button>
    </div>

    <!-- 1. Roles Table -->
    <div v-if="activeSection === 'roles'" data-testid="roles-panel-roles">
      <DataTable
        :columns="roleColumns"
        :items="roles"
        :total="rolesTotal"
        :limit="100"
        :offset="0"
        :search="rolesSearch"
        :loading="rolesLoading"
        :error="rolesError"
        search-placeholder="Search role ID or description…"
        caption="Built-in and custom RBAC roles"
        @update:search="(q) => { rolesSearch = q; loadRoles() }"
        @retry="loadRoles"
      >
        <template #filters>
          <label :for="roleKindFilterId" class="cr-inline-filter-label">
            <span>Kind</span>
            <select
              :id="roleKindFilterId"
              v-model="roleKindFilter"
              class="cr-select cr-select-compact"
              data-testid="roles-kind-filter"
              @change="loadRoles"
            >
              <option value="">All kinds</option>
              <option value="builtin_platform">Built-in Platform</option>
              <option value="builtin_range">Built-in Range</option>
              <option value="custom">Custom</option>
            </select>
          </label>
        </template>

        <template #cell-id="{ row }">
          <div style="display: flex; flex-direction: column; gap: 2px">
            <div style="display: flex; align-items: center; gap: 6px">
              <strong :data-testid="`role-row-id-${row.id}`">{{ row.id }}</strong>
              <span v-if="!row.editable" class="cr-format-tag">Read-only</span>
            </div>
            <span v-if="row.description" style="font-size: 12px; color: var(--cr-ink-muted)">
              {{ row.description }}
            </span>
          </div>
        </template>

        <template #cell-kind="{ row }">
          <StatusBadge
            :status="row.kind === 'custom' ? 'active' : 'approved'"
            :label="
              row.kind === 'builtin_platform'
                ? 'Built-in Platform'
                : row.kind === 'builtin_range'
                  ? 'Built-in Range'
                  : 'Custom'
            "
            :dot="false"
          />
        </template>

        <template #cell-permissions="{ row }">
          <span style="font-size: 12.5px">
            {{ row.permissions.length }} outright
            <template v-if="row.conditional_permissions.length > 0">
              · {{ row.conditional_permissions.length }} conditional
            </template>
          </span>
        </template>

        <template #cell-version="{ row }">
          <span>{{ row.version !== null ? `v${row.version}` : '—' }}</span>
        </template>

        <template #row-actions="{ row }">
          <div style="display: inline-flex; gap: 6px; justify-content: flex-end">
            <button
              type="button"
              class="cr-btn cr-btn-sm"
              :data-testid="`role-inspect-btn-${row.id}`"
              @click="openRoleInspector(row)"
            >
              Inspect
            </button>
            <button
              v-if="row.editable && canManageRoles"
              type="button"
              class="cr-btn cr-btn-sm"
              :data-testid="`role-edit-btn-${row.id}`"
              @click="openEditRoleModal(row)"
            >
              Edit
            </button>
            <button
              v-if="row.editable && canManageRoles"
              type="button"
              class="cr-btn cr-btn-sm cr-btn-danger"
              :data-testid="`role-delete-btn-${row.id}`"
              @click="onDeleteCustomRole(row)"
            >
              Delete
            </button>
          </div>
        </template>
      </DataTable>
    </div>

    <!-- 2. Scoped Assignments + Platform Administrators -->
    <div v-else-if="activeSection === 'assignments'" data-testid="roles-panel-assignments">
      <div
        v-if="auth.isPlatformAdmin.value && platformAdmins.length > 0"
        class="cr-card"
        style="margin-bottom: 16px"
        data-testid="platform-admins-card"
      >
        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px">
          <div>
            <h2 style="margin: 0; font-size: 16px">Platform Administrators</h2>
            <p class="cr-field-desc">
              Platform administration is held by account flag at platform scope. Removing the last
              active platform administrator is strictly refused (Invariant 15).
            </p>
          </div>
        </div>
        <div style="display: flex; flex-direction: column; gap: 8px">
          <div
            v-for="adm in platformAdmins"
            :key="adm.id"
            class="cr-perm-row"
            :data-testid="`platform-admin-row-${adm.login}`"
          >
            <div>
              <strong>{{ adm.display_name }}</strong>
              <span style="margin-left: 6px; font-size: 12.5px; color: var(--cr-ink-secondary)">
                ({{ adm.login }})
              </span>
              <div
                v-if="isSoleActivePlatformAdmin(adm, knownUsers)"
                style="font-size: 12px; color: var(--cr-warning-ink); font-weight: 600; margin-top: 2px"
                :data-testid="`last-platform-admin-reason-${adm.login}`"
              >
                Last active platform administrator — cannot be removed or disabled.
              </div>
            </div>
            <button
              type="button"
              class="cr-btn cr-btn-sm cr-btn-danger"
              :data-testid="`remove-platform-admin-btn-${adm.login}`"
              @click="onRemovePlatformAdmin(adm)"
            >
              Remove Platform Admin
            </button>
          </div>
        </div>
      </div>

      <DataTable
        :columns="assignmentColumns"
        :items="assignments"
        :total="assignmentsTotal"
        :limit="100"
        :offset="0"
        :search="assignmentsSearch"
        :loading="assignmentsLoading"
        :error="assignmentsError"
        search-placeholder="Search user, role, or project…"
        caption="Scoped role assignments"
        @update:search="(q) => { assignmentsSearch = q; loadAssignments() }"
        @retry="loadAssignments"
      >
        <template #filters>
          <label :for="assignStatusFilterId" class="cr-inline-filter-label">
            <span>Status</span>
            <select
              :id="assignStatusFilterId"
              v-model="assignmentStatusFilter"
              class="cr-select cr-select-compact"
              data-testid="assignments-status-filter"
              @change="loadAssignments"
            >
              <option value="active">Active</option>
              <option value="revoked">Revoked</option>
              <option value="all">All</option>
            </select>
          </label>
        </template>

        <template #cell-user_id="{ row }">
          <span>{{ formatUserLabel(row.user_id) }}</span>
        </template>

        <template #cell-role="{ row }">
          <code class="cr-format-tag">{{ row.role }}</code>
        </template>

        <template #cell-scope="{ row }">
          <span>
            {{ row.scope }}
            <template v-if="row.tenant"> · {{ row.tenant }}</template>
            <template v-if="row.project"> / {{ row.project }}</template>
          </span>
        </template>

        <template #cell-active="{ row }">
          <StatusBadge
            :status="row.active ? 'active' : 'revoked'"
            :label="row.active ? 'Active' : 'Revoked'"
          />
        </template>

        <template #cell-created_at="{ row }">
          <span>{{ formatTimestamp(row.created_at) }}</span>
        </template>

        <template #row-actions="{ row }">
          <button
            v-if="row.active && canAssignRoles"
            type="button"
            class="cr-btn cr-btn-sm cr-btn-danger"
            :data-testid="`revoke-assignment-btn-${row.id}`"
            @click="onRevokeAssignment(row)"
          >
            Revoke
          </button>
        </template>
      </DataTable>
    </div>

    <!-- 3. Effective Permissions Inspector -->
    <div v-else-if="activeSection === 'effective'" class="cr-card" data-testid="roles-panel-effective">
      <div style="display: flex; flex-wrap: wrap; align-items: flex-end; gap: 12px; margin-bottom: 16px">
        <div style="flex: 1; min-width: 260px">
          <label class="cr-field-label" :for="inspectUserId">Inspect User Account</label>
          <select
            v-if="knownUsers.length > 0"
            :id="inspectUserId"
            v-model="effectiveTargetUserId"
            class="cr-select"
            data-testid="effective-user-select"
            @change="loadEffectiveForTarget"
          >
            <option v-for="u in knownUsers" :key="u.id" :value="u.id">
              {{ u.display_name }} ({{ u.login }}) — {{ u.id }}
            </option>
          </select>
          <input
            v-else
            :id="inspectUserId"
            v-model="effectiveTargetUserId"
            type="text"
            class="cr-input"
            placeholder="usr_..."
            data-testid="effective-user-input"
          />
        </div>
        <button
          type="button"
          class="cr-btn cr-btn-primary"
          :disabled="effectiveLoading"
          data-testid="effective-inspect-btn"
          @click="loadEffectiveForTarget"
        >
          Inspect Effective Permissions
        </button>
      </div>

      <ErrorBanner v-if="effectiveError" :error="effectiveError" style="margin-bottom: 14px" />

      <div v-if="effectiveLoading" style="font-size: 13px; color: var(--cr-ink-muted)">
        Calculating effective permissions…
      </div>
      <div v-else-if="effectiveReport" data-testid="effective-permissions-report">
        <p style="margin: 0 0 12px; font-size: 13px; color: var(--cr-ink-secondary)">
          Tenant: <strong>{{ effectiveReport.tenant }}</strong> ·
          <strong>{{ effectiveReport.permissions.length }}</strong> effective permission(s)
        </p>

        <div style="display: flex; flex-direction: column; gap: 8px">
          <div
            v-for="perm in effectiveReport.permissions"
            :key="perm.permission"
            class="cr-perm-row"
            :data-testid="`effective-perm-${perm.permission}`"
          >
            <div>
              <div style="display: flex; align-items: center; gap: 8px">
                <code>{{ perm.permission }}</code>
                <span class="cr-format-tag">{{ perm.area }}</span>
                <StatusBadge
                  :status="perm.conditional ? 'warning' : 'approved'"
                  :label="perm.conditional ? 'Conditional (reservation window)' : 'Outright'"
                  :dot="false"
                />
              </div>
              <p class="cr-field-desc" style="margin-top: 3px">{{ perm.description }}</p>
            </div>
            <div style="display: flex; flex-wrap: wrap; gap: 6px; justify-content: flex-end">
              <span
                v-for="(grant, idx) in perm.grants"
                :key="idx"
                class="cr-format-tag"
                :data-testid="`effective-grant-${perm.permission}-${idx}`"
              >
                role={{ grant.role }} ({{ grant.scope }}{{ grant.assignment_id ? `, ${grant.assignment_id}` : '' }})
              </span>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- 4. Grouped Read-Only Permission Catalog -->
    <div v-else class="cr-card" data-testid="roles-panel-catalog">
      <div class="cr-field" style="max-width: 380px">
        <label class="cr-field-label" :for="catalogFilterId">Filter permission catalog</label>
        <input
          :id="catalogFilterId"
          v-model="catalogSearch"
          type="search"
          class="cr-input"
          placeholder="Search permission ID, area, or description…"
          data-testid="catalog-search-input"
        />
      </div>

      <div style="display: flex; flex-direction: column; gap: 16px">
        <div
          v-for="group in filteredCatalogAreas"
          :key="group.area"
          class="cr-fieldset"
          :data-testid="`catalog-area-${group.area}`"
        >
          <h2 style="margin: 0 0 8px; font-size: 14px; text-transform: capitalize">
            {{ group.area }} ({{ group.permissions.length }})
          </h2>
          <div style="display: flex; flex-direction: column; gap: 8px">
            <div
              v-for="spec in group.permissions"
              :key="spec.id"
              class="cr-perm-row"
            >
              <div>
                <div style="display: flex; align-items: center; gap: 8px">
                  <code>{{ spec.id }}</code>
                  <StatusBadge
                    v-if="spec.restricted"
                    status="warning"
                    label="Restricted (built-in approvers only)"
                    :dot="false"
                  />
                </div>
                <p class="cr-field-desc" style="margin-top: 2px">{{ spec.description }}</p>
              </div>
              <StatusBadge
                :status="actorOutrightPermissions.has(spec.id) ? 'approved' : 'neutral'"
                :label="actorOutrightPermissions.has(spec.id) ? 'Held by you' : 'Not held'"
                :dot="false"
              />
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- Custom Role Builder Modal -->
    <ModalDialog
      :open="editorOpen"
      :title="editingRole ? `Edit Custom Role: ${editingRole.id}` : 'Create Custom Role'"
      wide
      test-id="custom-role-editor-dialog"
      @close="editorOpen = false"
    >
      <ErrorBanner
        v-if="editorError"
        :error="editorError"
        dismissible
        style="margin-bottom: 14px"
        @dismiss="editorError = null"
      />

      <form id="cr-custom-role-form" novalidate @submit.prevent="submitRoleEditor">
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px">
          <div class="cr-field">
            <label class="cr-field-label" :for="roleIdInputId">
              Custom role ID <span class="cr-required-star" aria-hidden="true">*</span>
            </label>
            <input
              :id="roleIdInputId"
              v-model="formRoleId"
              type="text"
              class="cr-input"
              placeholder="e.g. soc_observer"
              :disabled="Boolean(editingRole)"
              required
              data-testid="role-editor-id-input"
            />
          </div>

          <div class="cr-field">
            <label class="cr-field-label" :for="roleDescInputId">Description</label>
            <input
              :id="roleDescInputId"
              v-model="formRoleDesc"
              type="text"
              class="cr-input"
              placeholder="Describe what this custom role authorizes"
              data-testid="role-editor-desc-input"
            />
          </div>
        </div>

        <div class="cr-banner cr-banner-info" style="margin-bottom: 12px">
          <ShellIcon name="info" :size="17" />
          <span>
            Safety Invariant 15: you may only grant permissions that your own account holds outright.
            Approver-grade and unheld permissions are disabled below with the exact reason.
          </span>
        </div>

        <div class="cr-perm-catalog-scroll" data-testid="role-editor-permissions-list">
          <fieldset
            v-for="group in catalogAreas"
            :key="group.area"
            class="cr-fieldset"
          >
            <legend style="text-transform: capitalize">{{ group.area }}</legend>
            <div style="display: flex; flex-direction: column; gap: 8px; padding-bottom: 6px">
              <div
                v-for="spec in group.permissions"
                :key="spec.id"
                class="cr-perm-choice"
                :class="{ disabled: !explainPermissionChoice(spec, actorOutrightPermissions).selectable }"
                :data-testid="`role-perm-row-${spec.id}`"
              >
                <label class="cr-checkbox-row" :for="`cr-perm-cb-${spec.id}`">
                  <input
                    :id="`cr-perm-cb-${spec.id}`"
                    type="checkbox"
                    :checked="formSelectedPerms.has(spec.id)"
                    :disabled="!explainPermissionChoice(spec, actorOutrightPermissions).selectable"
                    :data-testid="`role-perm-checkbox-${spec.id}`"
                    @change="
                      togglePermissionInEditor(
                        spec.id,
                        explainPermissionChoice(spec, actorOutrightPermissions).selectable,
                      )
                    "
                  />
                  <code>{{ spec.id }}</code>
                </label>
                <p class="cr-field-desc" style="margin-left: 24px">{{ spec.description }}</p>
                <p
                  v-if="explainPermissionChoice(spec, actorOutrightPermissions).reason"
                  class="cr-perm-disabled-reason"
                  :data-testid="`role-perm-reason-${spec.id}`"
                >
                  {{ explainPermissionChoice(spec, actorOutrightPermissions).reason }}
                </p>
              </div>
            </div>
          </fieldset>
        </div>
      </form>

      <template #footer>
        <button type="button" class="cr-btn" :disabled="editorBusy" @click="editorOpen = false">
          Cancel
        </button>
        <button
          type="submit"
          form="cr-custom-role-form"
          class="cr-btn cr-btn-primary"
          :disabled="editorBusy"
          data-testid="role-editor-submit-btn"
        >
          {{ editorBusy ? 'Saving…' : editingRole ? 'Save New Role Version' : 'Create Custom Role' }}
        </button>
      </template>
    </ModalDialog>

    <!-- Assign Role Modal -->
    <ModalDialog
      :open="assignOpen"
      title="Create Scoped Role Assignment"
      test-id="assign-role-dialog"
      @close="assignOpen = false"
    >
      <ErrorBanner
        v-if="assignError"
        :error="assignError"
        dismissible
        style="margin-bottom: 14px"
        @dismiss="assignError = null"
      />

      <form id="cr-assign-role-form" novalidate @submit.prevent="submitAssignRole">
        <div class="cr-field">
          <label class="cr-field-label" :for="assignUserId">
            User <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <select
            v-if="knownUsers.length > 0"
            :id="assignUserId"
            v-model="assignUserValue"
            class="cr-select"
            data-testid="assign-user-select"
          >
            <option v-for="u in knownUsers" :key="u.id" :value="u.id">
              {{ u.display_name }} ({{ u.login }}) — {{ u.id }}
            </option>
          </select>
          <input
            v-else
            :id="assignUserId"
            v-model="assignUserValue"
            type="text"
            class="cr-input"
            placeholder="usr_..."
            data-testid="assign-user-input"
          />
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="assignRoleId">
            Role <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <select
            :id="assignRoleId"
            v-model="assignRoleValue"
            class="cr-select"
            data-testid="assign-role-select"
          >
            <option v-for="r in assignableRoles" :key="r.id" :value="r.id">
              {{ r.id }} ({{ r.kind === 'custom' ? 'custom' : 'built-in' }})
            </option>
          </select>
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="assignScopeId">Assignment scope</label>
          <select
            :id="assignScopeId"
            v-model="assignScopeValue"
            class="cr-select"
            data-testid="assign-scope-select"
          >
            <option value="tenant">Tenant</option>
            <option value="project">Project</option>
            <option v-if="auth.isPlatformAdmin.value" value="platform">Platform</option>
          </select>
        </div>

        <div v-if="assignScopeValue !== 'platform'" class="cr-field">
          <label class="cr-field-label" :for="assignTenantId">Tenant</label>
          <input
            :id="assignTenantId"
            v-model="assignTenantValue"
            type="text"
            class="cr-input"
            :readonly="!auth.isPlatformAdmin.value"
            data-testid="assign-tenant-input"
          />
        </div>

        <div v-if="assignScopeValue === 'project'" class="cr-field">
          <label class="cr-field-label" :for="assignProjectId">
            Project <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="assignProjectId"
            v-model="assignProjectValue"
            type="text"
            class="cr-input"
            placeholder="e.g. blue-team-q4"
            data-testid="assign-project-input"
          />
        </div>
      </form>

      <template #footer>
        <button type="button" class="cr-btn" :disabled="assignBusy" @click="assignOpen = false">
          Cancel
        </button>
        <button
          type="submit"
          form="cr-assign-role-form"
          class="cr-btn cr-btn-primary"
          :disabled="assignBusy"
          data-testid="assign-submit-btn"
        >
          {{ assignBusy ? 'Assigning…' : 'Assign Role' }}
        </button>
      </template>
    </ModalDialog>

    <!-- Role Inspector Drawer -->
    <SlideDrawer
      :open="Boolean(inspectedRole)"
      :title="inspectedRole ? `Role: ${inspectedRole.id}` : 'Role Details'"
      :subtitle="inspectedRole ? `${inspectedRole.kind} · hash ${inspectedRole.content_hash.slice(0, 18)}…` : ''"
      test-id="role-inspector-drawer"
      @close="inspectedRole = null"
    >
      <div v-if="inspectedRole" style="display: flex; flex-direction: column; gap: 14px">
        <div v-if="!inspectedRole.editable" class="cr-banner cr-banner-info">
          <ShellIcon name="lock" :size="16" />
          <span>Built-in roles are immutable and cannot be edited or deleted.</span>
        </div>

        <div v-if="inspectedRole.description">
          <div class="cr-field-label">Description</div>
          <p style="margin: 4px 0 0; font-size: 13.5px">{{ inspectedRole.description }}</p>
        </div>

        <div>
          <div class="cr-field-label">Outright Permissions ({{ inspectedRole.permissions.length }})</div>
          <div style="display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px">
            <code
              v-for="p in inspectedRole.permissions"
              :key="p"
              class="cr-format-tag"
            >
              {{ p }}
            </code>
            <span v-if="inspectedRole.permissions.length === 0" class="cr-field-desc">None</span>
          </div>
        </div>

        <div v-if="inspectedRole.conditional_permissions.length > 0">
          <div class="cr-field-label">
            Conditional Permissions ({{ inspectedRole.conditional_permissions.length }})
          </div>
          <div style="display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px">
            <code
              v-for="cp in inspectedRole.conditional_permissions"
              :key="cp"
              class="cr-format-tag"
            >
              {{ cp }}
            </code>
          </div>
        </div>

        <div v-if="roleVersions.length > 0">
          <div class="cr-field-label">Version History</div>
          <div style="display: flex; flex-direction: column; gap: 6px; margin-top: 6px">
            <div
              v-for="ver in roleVersions"
              :key="ver.version ?? 0"
              class="cr-card"
              style="padding: 8px 12px; font-size: 12.5px"
            >
              <strong>v{{ ver.version }}</strong> · {{ ver.permissions.length }} permissions ·
              {{ formatTimestamp(ver.created_at) }}
            </div>
          </div>
        </div>
      </div>
    </SlideDrawer>
  </section>
</template>

<style scoped>
.cr-section-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 16px;
}

.cr-section-tab {
  border: 1px solid var(--cr-border-strong);
  background: var(--cr-surface);
  color: var(--cr-ink-secondary);
  border-radius: 8px;
  padding: 7px 14px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}

.cr-section-tab.active {
  background: var(--cr-primary);
  border-color: var(--cr-primary);
  color: var(--cr-primary-ink);
}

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

.cr-perm-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border-radius: var(--cr-radius-sm);
  border: 1px solid var(--cr-border);
  background: var(--cr-surface);
}

.cr-perm-catalog-scroll {
  max-height: 360px;
  overflow-y: auto;
  padding-right: 4px;
}

.cr-perm-choice {
  padding: 6px 8px;
  border-radius: var(--cr-radius-sm);
  border: 1px solid var(--cr-border);
  background: var(--cr-surface);
}

.cr-perm-choice.disabled {
  background: var(--cr-surface-subtle);
}

.cr-perm-disabled-reason {
  margin: 4px 0 0 24px;
  font-size: 12px;
  font-weight: 600;
  color: var(--cr-warning-ink);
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
