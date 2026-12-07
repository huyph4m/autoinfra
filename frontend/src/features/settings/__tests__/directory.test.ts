import { describe, expect, it } from 'vitest'
import { visibleNavGroups } from '../../../shell/registry'
import adminFeature from '../../admin/register'
import {
  SETTINGS_DIRECTORY_SECTIONS,
  buildSetupChecklistItems,
  resolveDirectorySections,
} from '../directory'
import settingsFeature from '../register'
import type { SettingsPageGroupView, SettingsStatusView } from '../types'
import { resolveVirtualizationRoutes } from '../virtualizationSlot'

function makePermissionChecker(held: readonly string[]) {
  const set = new Set(held)
  return (perms?: readonly string[], mode: 'all' | 'any' = 'all') => {
    if (!perms || perms.length === 0) return true
    return mode === 'any' ? perms.some((p) => set.has(p)) : perms.every((p) => set.has(p))
  }
}

const SAMPLE_STATUS: SettingsStatusView = {
  storage: 'memory',
  storage_persistent: false,
  storage_warning: 'Storage is in-memory',
  pending_restarts: [],
  overridden_env_vars: [],
  redundant_stored_settings: [],
  bootstrap: {
    configured: true,
    login: 'admin',
    display_name: 'Platform Admin',
    tenant: 'acme',
    password_ref: 'secret://bootstrap/admin',
    password_variable: 'CR_SECRET_BOOTSTRAP_ADMIN_PASSWORD',
    password_ref_resolved: true,
    platform_admin_exists: true,
    assignments: [],
  },
  secret_references: [],
  setup_checklist: {
    platform_admin_exists: true,
    durable_storage: false,
    tenant_quota_configured: true,
    health_scheduler_enabled: false,
    instance_sweeper_enabled: true,
    all_secrets_resolved: true,
  },
  encrypted_secret_store_available: false,
}

describe('T73 Settings feature registration & RBAC navigation (c1)', () => {
  it('registers Settings as the FIRST entry of navGroup admin when caller holds settings.view', () => {
    const canAll = () => true
    const groups = visibleNavGroups([adminFeature, settingsFeature], canAll)
    const adminGroup = groups.find((g) => g.group === 'admin')
    expect(adminGroup).toBeDefined()
    expect(adminGroup!.items[0].id).toBe('settings')
    expect(adminGroup!.items[0].label).toBe('Settings')
    expect(adminGroup!.items[0].to).toBe('/settings')
    expect(adminGroup!.items[0].icon).toBe('settings')
    expect(adminGroup!.items[1].id).toBe('admin-users')
  })

  it('omits Settings from the navigation rail when caller lacks settings.view', () => {
    const checker = makePermissionChecker(['user.manage', 'audit.view'])
    const groups = visibleNavGroups([adminFeature, settingsFeature], checker)
    const adminGroup = groups.find((g) => g.group === 'admin')
    expect(adminGroup).toBeDefined()
    expect(adminGroup!.items.map((i) => i.id)).not.toContain('settings')
  })

  it('requires settings.view on every registered Settings route', () => {
    for (const r of settingsFeature.routes) {
      expect(r.meta?.requiredPermissions).toContain('settings.view')
    }
  })

  it('provides fallback virtualization routes and allows T78 ./virtualization/register.ts override', () => {
    const fallback = resolveVirtualizationRoutes({})
    expect(fallback.map((r) => r.path)).toEqual([
      '/settings/virtualization',
      '/settings/virtualization/new',
    ])

    const customRoutes = [
      { path: '/settings/virtualization', name: 't78-list', redirect: '/settings' },
      { path: '/settings/virtualization/new', name: 't78-wizard', redirect: '/settings' },
    ]
    const plugged = resolveVirtualizationRoutes({
      './virtualization/register.ts': { default: customRoutes },
    })
    expect(plugged).toEqual(customRoutes)
  })
})

describe('T73 Settings Home directory sections & filtering (c1, A4.1)', () => {
  it('renders all 6 A4.1 sections in exact order for a platform administrator', () => {
    const sections = resolveDirectorySections(() => true)
    expect(sections.map((s) => s.title)).toEqual([
      'GETTING STARTED',
      'PLATFORM CONFIGURATION',
      'VIRTUALIZATION & INFRASTRUCTURE',
      'USERS, TENANTS & ACCESS',
      'KNOWLEDGE CENTER',
      'SECURITY, SECRETS & AUDIT',
    ])
    expect(SETTINGS_DIRECTORY_SECTIONS).toHaveLength(6)
    // Verify external Administration links carry external: true
    const gettingStarted = sections[0]
    expect(gettingStarted.links.find((l) => l.label === 'Add a connection')?.external).toBe(true)
    expect(gettingStarted.links.find((l) => l.label === 'Invite a user')?.external).toBe(true)
    expect(gettingStarted.links.find((l) => l.label === 'Setup checklist')?.external).toBeFalsy()
  })

  it('hides links whose target route permissions the caller lacks', () => {
    const onlySettingsView = makePermissionChecker(['settings.view'])
    const sections = resolveDirectorySections(onlySettingsView)
    const allLabels = sections.flatMap((s) => s.links.map((l) => l.label))

    expect(allLabels).toContain('Setup checklist')
    expect(allLabels).toContain('Storage & data')
    expect(allLabels).toContain('Schedulers')
    expect(allLabels).toContain('Tenant quotas')
    expect(allLabels).toContain('Secret references')

    // Admin and virtualization.manage links are omitted
    expect(allLabels).not.toContain('Add a connection')
    expect(allLabels).not.toContain('Invite a user')
    expect(allLabels).not.toContain('Users')
    expect(allLabels).not.toContain('Roles & permissions')
    expect(allLabels).not.toContain('Connections')
    expect(allLabels).not.toContain('Integration health')
    expect(allLabels).not.toContain('Node definitions')
    expect(allLabels).not.toContain('VPN sessions')
    expect(allLabels).not.toContain('Audit log')
    expect(allLabels).not.toContain('Virtualization platforms')
    expect(allLabels).not.toContain('Add a virtualization platform')

    // Granting audit.view reveals Audit log ↗ while keeping Users ↗ hidden
    const withAudit = resolveDirectorySections(
      makePermissionChecker(['settings.view', 'audit.view']),
    )
    const withAuditLabels = withAudit.flatMap((s) => s.links.map((l) => l.label))
    expect(withAuditLabels).toContain('Audit log')
    expect(withAuditLabels).not.toContain('Users')
  })

  it('narrows links and sections by filter query across link labels and catalog env vars', () => {
    const catalogPages: SettingsPageGroupView[] = [
      {
        section: 'PLATFORM CONFIGURATION',
        page: 'API & jobs',
        page_id: 'api-jobs',
        items: [
          {
            key: 'max_request_bytes',
            settings_field: 'max_request_bytes',
            sub_fields: [],
            section: 'PLATFORM CONFIGURATION',
            page: 'API & jobs',
            page_id: 'api-jobs',
            label: 'Maximum request body size',
            description: 'Largest accepted HTTP request body in bytes',
            value_type: 'integer',
            bounds: {
              minimum: 1024,
              exclusive_minimum: null,
              maximum: 67108864,
              choices: [],
              unit: 'bytes',
              pattern: null,
              properties: null,
              summary: '1 KiB to 64 MiB',
            },
            default: 2097152,
            source_variables: ['CYBERRANGE_MAX_REQUEST_BYTES'],
            apply: 'restart',
            editable: true,
            sensitive: false,
            warning: null,
            read_only_reason: null,
            effective_value: 2097152,
            stored_value: null,
            has_stored_value: false,
            pending_value: null,
            pending_restart: false,
            source: 'default',
            revision: 0,
            change_id: null,
            updated_at: null,
            updated_by: null,
            secret_resolved: null,
            can_edit: true,
          },
        ],
      },
    ]

    const byLabel = resolveDirectorySections(() => true, 'Audit paging', catalogPages)
    expect(byLabel).toHaveLength(1)
    expect(byLabel[0].title).toBe('SECURITY, SECRETS & AUDIT')
    expect(byLabel[0].links.map((l) => l.label)).toEqual(['Audit paging'])

    const byEnvVar = resolveDirectorySections(
      () => true,
      'CYBERRANGE_MAX_REQUEST_BYTES',
      catalogPages,
    )
    expect(byEnvVar).toHaveLength(1)
    expect(byEnvVar[0].links.map((l) => l.label)).toEqual(['API & jobs'])

    const noMatch = resolveDirectorySections(() => true, 'zzzz-nonexistent-setting', catalogPages)
    expect(noMatch).toEqual([])
  })

  it('dynamically appends any new catalog page returned by the API without new screen code', () => {
    const extraPages: SettingsPageGroupView[] = [
      {
        section: 'PLATFORM CONFIGURATION',
        page: 'Telemetry retention',
        page_id: 'telemetry-retention',
        items: [],
      },
    ]
    const sections = resolveDirectorySections(() => true, '', extraPages)
    const platform = sections.find((s) => s.title === 'PLATFORM CONFIGURATION')!
    expect(platform.links.map((l) => l.to)).toContain('/settings/telemetry-retention')
  })
})

describe('T73 Setup Checklist items (c6, A4.1)', () => {
  it('builds all 7 A4.1 readiness checks with permitted fix links', () => {
    const adminChecklist = buildSetupChecklistItems(SAMPLE_STATUS, () => true)
    expect(adminChecklist).toHaveLength(7)
    expect(adminChecklist.map((i) => i.id)).toEqual([
      'platform_admin_exists',
      'durable_storage',
      'tenant_quota_configured',
      'virtualization_platform_polled',
      'health_scheduler_enabled',
      'instance_sweeper_enabled',
      'all_secrets_resolved',
    ])
    expect(adminChecklist.find((i) => i.id === 'durable_storage')?.ready).toBe(false)
    expect(adminChecklist.find((i) => i.id === 'durable_storage')?.fixTo).toBe(
      '/settings/storage-data',
    )
    expect(adminChecklist.find((i) => i.id === 'virtualization_platform_polled')?.fixTo).toBe(
      '/settings/virtualization',
    )

    // Viewer without virtualization.manage links to /settings/monitoring-polling instead of /settings/virtualization
    const viewerChecklist = buildSetupChecklistItems(
      SAMPLE_STATUS,
      makePermissionChecker(['settings.view']),
    )
    expect(viewerChecklist.find((i) => i.id === 'virtualization_platform_polled')?.fixTo).toBe(
      '/settings/monitoring-polling',
    )
  })
})
