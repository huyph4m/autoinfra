import type { SettingsLink } from '../../shell'
import type {
  SettingsPageGroupView,
  SettingsStatusView,
} from './types'

export type PermissionChecker = (
  permissions?: readonly string[],
  mode?: 'all' | 'any',
) => boolean

export interface SettingsDirectoryLinkSpec {
  id: string
  label: string
  to: string
  pageId?: string
  description?: string
  external?: boolean
  requiredPermissions?: readonly string[]
  permissionMode?: 'all' | 'any'
}

export interface SettingsDirectorySectionSpec {
  id: string
  title: string
  description: string
  icon: string
  links: readonly SettingsDirectoryLinkSpec[]
}

export interface ResolvedSettingsDirectorySection {
  id: string
  title: string
  description: string
  icon: string
  links: SettingsLink[]
}

/**
 * Six Settings & Administration directory cards in exact Amendment A4.1 order.
 * Links marked `external: true` open existing T63 Administration screens (`↗`).
 */
export const SETTINGS_DIRECTORY_SECTIONS: readonly SettingsDirectorySectionSpec[] = [
  {
    id: 'getting-started',
    title: 'GETTING STARTED',
    description: 'Set up the platform and connect the systems it runs on.',
    icon: 'check',
    links: [
      {
        id: 'gs-setup-checklist',
        label: 'Setup checklist',
        to: '/settings/setup-checklist',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'gs-add-virtualization',
        label: 'Add a virtualization platform',
        to: '/settings/virtualization/new',
        requiredPermissions: ['settings.view', 'virtualization.manage'],
        permissionMode: 'all',
      },
      {
        id: 'gs-add-connection',
        label: 'Add a connection',
        to: '/admin/connections',
        external: true,
        requiredPermissions: ['connection.manage'],
      },
      {
        id: 'gs-invite-user',
        label: 'Invite a user',
        to: '/admin/users',
        external: true,
        requiredPermissions: ['user.manage'],
      },
      {
        id: 'gs-tenant-quotas',
        label: 'Set tenant quotas',
        to: '/settings/tenant-quotas',
        pageId: 'tenant-quotas',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'gs-turn-on-schedulers',
        label: 'Turn on schedulers',
        to: '/settings/schedulers',
        pageId: 'schedulers',
        requiredPermissions: ['settings.view'],
      },
    ],
  },
  {
    id: 'platform-configuration',
    title: 'PLATFORM CONFIGURATION',
    description: 'Storage, API, background jobs and schedulers.',
    icon: 'settings',
    links: [
      {
        id: 'pc-storage-data',
        label: 'Storage & data',
        to: '/settings/storage-data',
        pageId: 'storage-data',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'pc-api-jobs',
        label: 'API & jobs',
        to: '/settings/api-jobs',
        pageId: 'api-jobs',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'pc-schedulers',
        label: 'Schedulers',
        to: '/settings/schedulers',
        pageId: 'schedulers',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'pc-environment-status',
        label: 'Environment & restart status',
        to: '/settings/environment-status',
        pageId: 'environment-status',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'pc-advanced',
        label: 'Advanced',
        to: '/settings/advanced',
        pageId: 'advanced',
        requiredPermissions: ['settings.view'],
      },
    ],
  },
  {
    id: 'virtualization-infrastructure',
    title: 'VIRTUALIZATION & INFRASTRUCTURE',
    description: 'vCenter platforms, inventory sites, monitoring and the access gateway.',
    icon: 'virtualization',
    links: [
      {
        id: 'vi-virtualization-platforms',
        label: 'Virtualization platforms',
        to: '/settings/virtualization',
        requiredPermissions: ['settings.view', 'virtualization.manage'],
        permissionMode: 'all',
      },
      {
        id: 'vi-add-virtualization',
        label: 'Add a virtualization platform',
        to: '/settings/virtualization/new',
        requiredPermissions: ['settings.view', 'virtualization.manage'],
        permissionMode: 'all',
      },
      {
        id: 'vi-monitoring-polling',
        label: 'Monitoring & polling',
        to: '/settings/monitoring-polling',
        pageId: 'monitoring-polling',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'vi-inventory-sites',
        label: 'Inventory sites',
        to: '/settings/inventory-sites',
        pageId: 'inventory-sites',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'vi-real-vcenter-opt-in',
        label: 'Real vCenter opt-in',
        to: '/settings/real-vcenter-opt-in',
        pageId: 'real-vcenter-opt-in',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'vi-vpn-gateway',
        label: 'VPN gateway',
        to: '/settings/vpn-gateway',
        pageId: 'vpn-gateway',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'vi-connections',
        label: 'Connections',
        to: '/admin/connections',
        external: true,
        requiredPermissions: ['connection.manage'],
      },
      {
        id: 'vi-integration-health',
        label: 'Integration health',
        to: '/admin/health',
        external: true,
        requiredPermissions: ['integration.view'],
      },
      {
        id: 'vi-node-definitions',
        label: 'Node definitions',
        to: '/admin/definitions',
        external: true,
        requiredPermissions: ['definition.manage', 'definition.approve'],
        permissionMode: 'any',
      },
    ],
  },
  {
    id: 'users-tenants-access',
    title: 'USERS, TENANTS & ACCESS',
    description: 'Accounts, roles, sign-in policy and quotas.',
    icon: 'users',
    links: [
      {
        id: 'uta-users',
        label: 'Users',
        to: '/admin/users',
        external: true,
        requiredPermissions: ['user.manage'],
      },
      {
        id: 'uta-roles',
        label: 'Roles & permissions',
        to: '/admin/roles',
        external: true,
        requiredPermissions: ['role.view'],
      },
      {
        id: 'uta-signin-session-policy',
        label: 'Sign-in & session policy',
        to: '/settings/signin-session-policy',
        pageId: 'signin-session-policy',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'uta-tenant-quotas',
        label: 'Tenant quotas',
        to: '/settings/tenant-quotas',
        pageId: 'tenant-quotas',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'uta-bootstrap-admin',
        label: 'Bootstrap administrator',
        to: '/settings/bootstrap-admin',
        pageId: 'bootstrap-admin',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'uta-vpn-sessions',
        label: 'VPN sessions',
        to: '/admin/vpn',
        external: true,
        requiredPermissions: ['vpn.session.view', 'vpn.session.revoke'],
        permissionMode: 'any',
      },
    ],
  },
  {
    id: 'knowledge-center',
    title: 'KNOWLEDGE CENTER',
    description: 'Storage, upload limits and allowed file types.',
    icon: 'knowledge',
    links: [
      {
        id: 'kc-storage-limits',
        label: 'Storage & limits',
        to: '/settings/knowledge-storage-limits',
        pageId: 'knowledge-storage-limits',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'kc-allowed-file-types',
        label: 'Allowed file types',
        to: '/settings/allowed-file-types',
        requiredPermissions: ['settings.view'],
      },
    ],
  },
  {
    id: 'security-secrets-audit',
    title: 'SECURITY, SECRETS & AUDIT',
    description: 'Secret references, signing and the audit trail.',
    icon: 'lock',
    links: [
      {
        id: 'ssa-secret-references',
        label: 'Secret references',
        to: '/settings/secret-references',
        pageId: 'secret-references',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'ssa-credential-store',
        label: 'Credential store',
        to: '/settings/credential-store',
        pageId: 'credential-store',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'ssa-manifest-signing',
        label: 'Run-manifest signing',
        to: '/settings/manifest-signing',
        pageId: 'manifest-signing',
        requiredPermissions: ['settings.view'],
      },
      {
        id: 'ssa-audit-log',
        label: 'Audit log',
        to: '/admin/audit',
        external: true,
        requiredPermissions: ['audit.view'],
      },
      {
        id: 'ssa-audit-paging',
        label: 'Audit paging',
        to: '/settings/audit-paging',
        pageId: 'audit-paging',
        requiredPermissions: ['settings.view'],
      },
    ],
  },
]

function buildPageSearchTerms(
  catalogPages: readonly SettingsPageGroupView[],
): Map<string, string[]> {
  const byPageId = new Map<string, string[]>()
  for (const group of catalogPages) {
    const terms: string[] = [group.page, group.page_id]
    for (const item of group.items) {
      terms.push(item.key, item.label, item.description, ...item.source_variables)
    }
    byPageId.set(group.page_id, terms)
  }
  return byPageId
}

/**
 * Filter the 6 A4.1 directory cards by RBAC permissions and live search query,
 * automatically surfacing any newly added catalog pages under their declared section.
 */
export function resolveDirectorySections(
  canAccess: PermissionChecker,
  filterQuery = '',
  catalogPages: readonly SettingsPageGroupView[] = [],
): ResolvedSettingsDirectorySection[] {
  const needle = filterQuery.trim().toLowerCase()
  const pageTerms = buildPageSearchTerms(catalogPages)

  const knownPageIds = new Set<string>()
  for (const sec of SETTINGS_DIRECTORY_SECTIONS) {
    for (const link of sec.links) {
      if (link.pageId) knownPageIds.add(link.pageId)
    }
  }

  const dynamicBySection = new Map<string, SettingsDirectoryLinkSpec[]>()
  for (const group of catalogPages) {
    if (knownPageIds.has(group.page_id)) continue
    const list = dynamicBySection.get(group.section) ?? []
    list.push({
      id: `dyn-${group.page_id}`,
      label: group.page,
      to: `/settings/${group.page_id}`,
      pageId: group.page_id,
      requiredPermissions: ['settings.view'],
    })
    dynamicBySection.set(group.section, list)
  }

  const resolved: ResolvedSettingsDirectorySection[] = []

  for (const sec of SETTINGS_DIRECTORY_SECTIONS) {
    const extra = dynamicBySection.get(sec.title) ?? []
    const permittedLinks = [...sec.links, ...extra].filter((link) =>
      canAccess(link.requiredPermissions, link.permissionMode ?? 'all'),
    )

    const matchingLinks = permittedLinks.filter((link) => {
      if (!needle) return true
      const haystacks: string[] = [link.label, link.description ?? '', sec.title]
      if (link.pageId) {
        const extraTerms = pageTerms.get(link.pageId)
        if (extraTerms) haystacks.push(...extraTerms)
      }
      return haystacks.some((h) => h.toLowerCase().includes(needle))
    })

    if (matchingLinks.length === 0) continue

    resolved.push({
      id: sec.id,
      title: sec.title,
      description: sec.description,
      icon: sec.icon,
      links: matchingLinks.map((link) => ({
        id: link.id,
        label: link.label,
        to: link.to,
        description: link.description,
        external: link.external,
      })),
    })
  }

  return resolved
}

export interface SetupChecklistItem {
  id: string
  title: string
  description: string
  ready: boolean
  statusLabel: string
  fixTo: string
  fixLabel: string
}

/**
 * Build the 7 read-only Setup Checklist rows specified by Amendment A4.1,
 * each linking to a page the caller is permitted to open.
 */
export function buildSetupChecklistItems(
  status: SettingsStatusView,
  canAccess: PermissionChecker,
): SetupChecklistItem[] {
  const c = status.setup_checklist
  const canManageVirt = canAccess(['settings.view', 'virtualization.manage'], 'all')
  const virtPolled = Boolean(c.virtualization_platform_polled)

  return [
    {
      id: 'platform_admin_exists',
      title: 'A platform administrator exists',
      description:
        'At least one active platform administrator account is provisioned for platform governance and approver-grade settings.',
      ready: Boolean(c.platform_admin_exists),
      statusLabel: c.platform_admin_exists ? 'Ready' : 'Action needed',
      fixTo: '/settings/bootstrap-admin',
      fixLabel: 'Bootstrap administrator',
    },
    {
      id: 'durable_storage',
      title: 'Durable storage (sqlite) is in use',
      description:
        status.storage_persistent
          ? `Control-plane records and Settings overrides are persisted in ${status.storage}.`
          : 'Control-plane storage is currently in-memory; stored settings and state are lost on process exit.',
      ready: Boolean(c.durable_storage),
      statusLabel: c.durable_storage ? 'Ready' : 'In-memory mode',
      fixTo: '/settings/storage-data',
      fixLabel: 'Storage & data',
    },
    {
      id: 'tenant_quota_configured',
      title: 'At least one tenant quota is set',
      description:
        'Concurrent compute, lab and access-grant limits are configured for active tenants (tenants without limits fail closed).',
      ready: Boolean(c.tenant_quota_configured),
      statusLabel: c.tenant_quota_configured ? 'Ready' : 'Action needed',
      fixTo: '/settings/tenant-quotas',
      fixLabel: 'Tenant quotas',
    },
    {
      id: 'virtualization_platform_polled',
      title: 'At least one virtualization platform has polled successfully',
      description:
        'Read-only virtualization monitoring has completed at least one inventory and capacity poll.',
      ready: virtPolled,
      statusLabel: virtPolled ? 'Ready' : 'Pending first poll',
      fixTo: canManageVirt ? '/settings/virtualization' : '/settings/monitoring-polling',
      fixLabel: canManageVirt ? 'Virtualization platforms' : 'Monitoring & polling',
    },
    {
      id: 'health_scheduler_enabled',
      title: 'The health scheduler is on',
      description:
        'Background integration health checks run on schedule so down integrations are detected before launch.',
      ready: Boolean(c.health_scheduler_enabled),
      statusLabel: c.health_scheduler_enabled ? 'On' : 'Off',
      fixTo: '/settings/schedulers',
      fixLabel: 'Schedulers',
    },
    {
      id: 'instance_sweeper_enabled',
      title: 'The instance sweeper is on',
      description:
        'Background expiry sweeps monitor active scenario instances to warn owners and reclaim expired reservations.',
      ready: Boolean(c.instance_sweeper_enabled),
      statusLabel: c.instance_sweeper_enabled ? 'On' : 'Off',
      fixTo: '/settings/schedulers',
      fixLabel: 'Schedulers',
    },
    {
      id: 'all_secrets_resolved',
      title: 'Every secret reference in use resolves',
      description:
        'All configured secret:// references resolve cleanly from environment variables or mounted secret files.',
      ready: Boolean(c.all_secrets_resolved),
      statusLabel: c.all_secrets_resolved ? 'All resolved' : 'Unresolved references',
      fixTo: '/settings/secret-references',
      fixLabel: 'Secret references',
    },
  ]
}
