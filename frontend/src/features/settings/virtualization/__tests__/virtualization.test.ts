import { describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../../../../shell'
import settingsFeature from '../../register'
import type { SecretReferenceStatusView } from '../../types'
import { resolveVirtualizationRoutes } from '../../virtualizationSlot'
import {
  createPlatformVCenterConnection,
  createVirtualizationPlatform,
  deleteVirtualizationPlatform,
  disableVirtualizationPlatform,
  enableVirtualizationPlatform,
  fetchPlatformTypes,
  fetchPlatforms,
  pollVirtualizationPlatform,
  probePlatformCandidate,
  updateVirtualizationPlatform,
  writeEncryptedSecret,
} from '../api'
import virtualizationRoutes from '../register'
import {
  computeProbeFingerprint,
  deriveNewCredentialSecretRef,
  envVarNamesForSecretRef,
  pickUniqueConnectionName,
  platformKindLabel,
  platformStatusLabel,
  platformStatusTone,
  resolveSecretRefStatus,
  validateMonitorEndpoint,
  validateNewCredentialFields,
  validatePlatformName,
  validatePlatformSecretRef,
  validatePollingInterval,
  validateVisibilityTenants,
} from '../validation'

describe('T78 auto-discovered route registration (c7)', () => {
  it('plugs /settings/virtualization and /settings/virtualization/new into settingsFeature via virtualizationSlot.ts without editing T73 register.ts', () => {
    const discovered = resolveVirtualizationRoutes()
    expect(discovered).toBe(virtualizationRoutes)
    expect(discovered.map((r) => r.path)).toEqual([
      '/settings/virtualization',
      '/settings/virtualization/new',
    ])

    for (const path of ['/settings/virtualization', '/settings/virtualization/new']) {
      const registered = settingsFeature.routes.find((r) => r.path === path)
      expect(registered).toBeDefined()
      expect(registered?.meta?.requiredPermissions).toEqual([
        'settings.view',
        'virtualization.manage',
      ])
      expect(registered?.meta?.permissionMode).toBe('all')
    }
  })
})

describe('T78 endpoint & platform name browser validation (c3, A4.3)', () => {
  it('accepts host and host:port endpoints and refuses scheme, path, query, userinfo, or out-of-range port', () => {
    expect(validateMonitorEndpoint('vcenter-west.lab.internal')).toBeNull()
    expect(validateMonitorEndpoint('vcenter-west.lab.internal:443')).toBeNull()
    expect(validateMonitorEndpoint('10.20.30.40:8443')).toBeNull()

    expect(validateMonitorEndpoint('')?.code).toBe('endpoint_required')
    expect(validateMonitorEndpoint('https://vcenter.lab.internal')?.code).toBe('invalid_endpoint')
    expect(validateMonitorEndpoint('http://vcenter.lab.internal:443')?.code).toBe(
      'invalid_endpoint',
    )
    expect(validateMonitorEndpoint('vcenter.lab.internal/sdk')?.code).toBe('invalid_endpoint')
    expect(validateMonitorEndpoint('vcenter.lab.internal?dc=east')?.code).toBe('invalid_endpoint')
    expect(validateMonitorEndpoint('admin@vcenter.lab.internal')?.code).toBe('invalid_endpoint')
    expect(validateMonitorEndpoint('admin:pass@vcenter.lab.internal')?.code).toBe(
      'invalid_endpoint',
    )
    expect(validateMonitorEndpoint('vcenter.lab.internal:0')?.code).toBe('invalid_endpoint')
    expect(validateMonitorEndpoint('vcenter.lab.internal:70000')?.code).toBe('invalid_endpoint')
  })

  it('validates platform display names and rejects embedded secret references', () => {
    expect(validatePlatformName('lab-west vCenter')).toBeNull()
    expect(validatePlatformName('   ')?.code).toBe('name_required')
    expect(validatePlatformName('x'.repeat(101))?.code).toBe('value_too_long')
    expect(validatePlatformName('Platform secret://vcenter/lab/west')?.code).toBe(
      'secret_value_forbidden',
    )
  })
})

describe('T78 secret reference env-var derivation, resolution status & New Credential mode (c4, D18)', () => {
  it('derives CR_SECRET_<UPPER_REF>_USERNAME and _PASSWORD matching backend env_var_names', () => {
    expect(envVarNamesForSecretRef('secret://vcenter/lab/west')).toEqual({
      usernameVariable: 'CR_SECRET_VCENTER_LAB_WEST_USERNAME',
      passwordVariable: 'CR_SECRET_VCENTER_LAB_WEST_PASSWORD',
    })
    expect(envVarNamesForSecretRef('not-a-secret-ref')).toBeNull()
    expect(envVarNamesForSecretRef('secret://')).toBeNull()
  })

  it('enforces platform-scoped [a-z0-9]+ secret:// segments and refuses tenant-scoped references', () => {
    expect(validatePlatformSecretRef('secret://vcenter/lab/west')).toBeNull()
    expect(validatePlatformSecretRef('', { allowEmpty: true })).toBeNull()
    expect(validatePlatformSecretRef('')?.code).toBe('credential_required')
    expect(validatePlatformSecretRef('vcenter/lab/west')?.code).toBe('invalid_secret_ref')
    expect(validatePlatformSecretRef('secret://VCENTER/WEST')?.code).toBe('invalid_secret_ref')
    expect(validatePlatformSecretRef('secret://vcenter/lab-west')?.code).toBe('invalid_secret_ref')
    expect(validatePlatformSecretRef('secret://vcenter/lab/v2')?.code).toBe('invalid_secret_ref')
    expect(validatePlatformSecretRef('secret://tenants/acme/vcenter')?.code).toBe(
      'tenant_secret_ref_forbidden',
    )
  })

  it('reports resolution status from Settings secret_references and updates from live probe outcome', () => {
    const known: SecretReferenceStatusView[] = [
      {
        ref: 'secret://vcenter/lab/east',
        used_by: [],
        versions: [],
        resolved: true,
      },
      {
        ref: 'secret://runs/api/signing',
        used_by: [],
        versions: [],
        resolved: false,
      },
    ]

    expect(resolveSecretRefStatus('secret://vcenter/lab/east', known, null, 'fp1')?.state).toBe(
      'resolved',
    )
    expect(resolveSecretRefStatus('secret://runs/api/signing', known, null, 'fp1')?.state).toBe(
      'unresolved',
    )
    expect(resolveSecretRefStatus('secret://vcenter/lab/west', known, null, 'fp1')?.state).toBe(
      'unverified',
    )

    // Probe failure with credential_unresolved marks brand-new ref unresolved
    expect(
      resolveSecretRefStatus(
        'secret://vcenter/lab/missing',
        known,
        {
          kind: 'failed',
          fingerprint: 'fp2',
          status: 'down',
          code: 'credential_unresolved',
          message: 'probe failed',
        },
        'fp2',
      )?.state,
    ).toBe('unresolved')

    // Passing probe marks brand-new ref resolved
    expect(
      resolveSecretRefStatus(
        'secret://vcenter/lab/west',
        known,
        {
          kind: 'passed',
          fingerprint: 'fp3',
          outcome: {
            ok: true,
            status: 'healthy',
            reason: 'ok',
            latency_ms: 4,
            product_version: '8.0.2',
            api_type: 'VirtualCenter',
            simulated: true,
            observed_at: '2026-12-07T00:00:00Z',
          },
        },
        'fp3',
      )?.state,
    ).toBe('resolved')
  })

  it('stops password mismatch in the browser and derives safe secret://vcenter/<slug> references', () => {
    expect(deriveNewCredentialSecretRef('Lab-West ReadOnly!')).toBe(
      'secret://vcenter/labwestreadonly',
    )
    expect(deriveNewCredentialSecretRef('v2')).toBe('secret://vcenter/credv2')
    expect(validatePlatformSecretRef(deriveNewCredentialSecretRef('v2'))).toBeNull()

    const mismatch = validateNewCredentialFields({
      credentialName: 'lab-west',
      username: 'svc@vsphere.local',
      password: 'Alpha-Password-99!',
      confirmPassword: 'Beta-Password-99!',
    })
    expect(mismatch.hasError).toBe(true)
    expect(mismatch.confirmPassword?.code).toBe('password_mismatch')

    const matched = validateNewCredentialFields({
      credentialName: 'lab-west',
      username: 'svc@vsphere.local',
      password: 'Alpha-Password-99!',
      confirmPassword: 'Alpha-Password-99!',
    })
    expect(matched.hasError).toBe(false)
    expect(matched.firstError).toBeNull()
  })
})

describe('T78 probe gate dirty fingerprint, polling bounds & D21 vocabulary (c3, c6)', () => {
  it('changes fingerprint whenever endpoint, TLS, CA ref, or credential changes without leaking password plaintext', () => {
    const base = {
      kind: 'vcenter' as const,
      endpoint: 'vc-west.lab.internal',
      tlsVerify: true,
      caRef: '',
      credentialMode: 'reference' as const,
      credentialRef: 'secret://vcenter/lab/west',
      refUsername: '',
      newCredentialName: '',
      newUsername: '',
      newPassword: '',
      newConfirmPassword: '',
    }
    const fpBase = computeProbeFingerprint(base)
    expect(computeProbeFingerprint({ ...base, endpoint: 'vc-east.lab.internal' })).not.toBe(fpBase)
    expect(computeProbeFingerprint({ ...base, tlsVerify: false })).not.toBe(fpBase)
    expect(computeProbeFingerprint({ ...base, caRef: 'secret://vcenter/ca' })).not.toBe(fpBase)
    expect(
      computeProbeFingerprint({ ...base, credentialRef: 'secret://vcenter/lab/east' }),
    ).not.toBe(fpBase)

    const secretMarker = 'Ultra-Secret-Marker-98765!'
    const fpNew = computeProbeFingerprint({
      ...base,
      credentialMode: 'new',
      newCredentialName: 'west',
      newUsername: 'svc@vsphere.local',
      newPassword: secretMarker,
      newConfirmPassword: secretMarker,
    })
    expect(fpNew).not.toContain(secretMarker)
  })

  it('enforces polling interval 60..3600 s, shared tenant validation, unique connection names, and D21 labels', () => {
    expect(validatePollingInterval('60')).toBeNull()
    expect(validatePollingInterval('3600')).toBeNull()
    expect(validatePollingInterval('59')?.code).toBe('out_of_bounds')
    expect(validatePollingInterval('3601')?.code).toBe('out_of_bounds')
    expect(validatePollingInterval('12.5')?.code).toBe('invalid_integer')

    expect(validateVisibilityTenants('platform_admins', [])).toBeNull()
    expect(validateVisibilityTenants('shared', [])?.code).toBe('shared_tenants_required')
    expect(validateVisibilityTenants('shared', ['acme'])).toBeNull()
    expect(validateVisibilityTenants('shared', ['bad tenant!'])?.code).toBe('invalid_tenant')

    expect(pickUniqueConnectionName('lab-west vCenter', [])).toBe('lab-west vCenter monitoring')
    expect(
      pickUniqueConnectionName('lab-west vCenter', ['lab-west vCenter monitoring']),
    ).toBe('lab-west vCenter monitoring 2')

    expect(platformKindLabel('vcenter')).toBe('VMware vCenter')
    expect(platformKindLabel('simulated')).toBe('Simulated provider')
    expect(platformStatusLabel('ok')).toBe('OK')
    expect(platformStatusTone('ok')).toBe('success')
    expect(platformStatusTone('stale')).toBe('warning')
    expect(platformStatusTone('auth_failed')).toBe('danger')
  })
})

describe('T78 virtualization setup & management API client wrappers', () => {
  it('calls exact T75 / T46 / T72 HTTP endpoints with idempotency keys on mutating creates', async () => {
    const mockClient: ApiClient = {
      get: vi.fn().mockImplementation(async (path: string) => {
        if (path === '/virtualization/platform-types') {
          return {
            types: [
              {
                kind: 'vcenter',
                name: 'VMware vCenter',
                description: 'Monitor a vCenter',
                connection_type: 'vcenter',
                icon: 'virtualization',
                supports_tls: true,
                requires_credential: true,
              },
            ],
          }
        }
        return { items: [], total: 0, limit: 200, offset: 0 }
      }),
      post: vi.fn().mockResolvedValue({ id: 'vpl_1', ok: true }),
      put: vi.fn().mockResolvedValue({ ref: 'secret://vcenter/west', version: 1, resolved: true }),
      patch: vi.fn().mockResolvedValue({ id: 'vpl_1' }),
      delete: vi.fn().mockResolvedValue(undefined),
    } as unknown as ApiClient

    const types = await fetchPlatformTypes(mockClient)
    expect(types).toHaveLength(1)
    expect(types[0].kind).toBe('vcenter')

    await fetchPlatforms({ q: 'east' }, mockClient)
    expect(mockClient.get).toHaveBeenCalledWith('/virtualization/platforms', {
      limit: 200,
      q: 'east',
    })

    await probePlatformCandidate(
      {
        kind: 'vcenter',
        endpoint: 'vc.lab.internal',
        credential_ref: 'secret://vcenter/lab/west',
        tls_verify: true,
      },
      mockClient,
    )
    expect(mockClient.post).toHaveBeenCalledWith('/virtualization/probe', {
      kind: 'vcenter',
      endpoint: 'vc.lab.internal',
      credential_ref: 'secret://vcenter/lab/west',
      tls_verify: true,
    })

    await writeEncryptedSecret(
      {
        ref: 'secret://vcenter/west',
        username: 'svc@vsphere.local',
        password: 'pw',
      },
      mockClient,
    )
    expect(mockClient.put).toHaveBeenCalledWith(
      '/secrets',
      { ref: 'secret://vcenter/west', username: 'svc@vsphere.local', password: 'pw' },
      expect.objectContaining({ idempotencyKey: expect.stringContaining('virt-secret') }),
    )

    await createPlatformVCenterConnection(
      {
        name: 'west monitoring',
        connection_type: 'vcenter',
        endpoint: 'vc.lab.internal',
        username: 'svc@vsphere.local',
        credential_ref: 'secret://vcenter/lab/west',
        tls_verify: true,
        ca_ref: null,
        shared_with: [],
      },
      mockClient,
    )
    expect(mockClient.post).toHaveBeenCalledWith(
      '/connections',
      expect.objectContaining({
        name: 'west monitoring',
        connection_type: 'vcenter',
        scope: 'platform',
        endpoint: 'vc.lab.internal',
        credential_ref: 'secret://vcenter/lab/west',
      }),
      expect.objectContaining({ idempotencyKey: expect.stringContaining('virt-conn') }),
    )

    await createVirtualizationPlatform(
      {
        name: 'West vCenter',
        kind: 'vcenter',
        connection_id: 'con_1',
        visibility: 'platform_admins',
        shared_with: [],
        metric_groups: {
          capacity: true,
          vm_inventory: true,
          utilization_history: true,
          alarms_and_events: true,
        },
        real_vcenter_opted_in: true,
        confirm_endpoint: 'vc.lab.internal',
      },
      mockClient,
    )
    expect(mockClient.post).toHaveBeenCalledWith(
      '/virtualization/platforms',
      expect.objectContaining({
        name: 'West vCenter',
        connection_id: 'con_1',
        real_vcenter_opted_in: true,
        confirm_endpoint: 'vc.lab.internal',
      }),
      expect.objectContaining({ idempotencyKey: expect.stringContaining('virt-platform') }),
    )

    await updateVirtualizationPlatform('vpl_1', { name: 'Renamed', revision: 2 }, mockClient)
    expect(mockClient.patch).toHaveBeenCalledWith('/virtualization/platforms/vpl_1', {
      name: 'Renamed',
      revision: 2,
    })

    await disableVirtualizationPlatform('vpl_1', 3, mockClient)
    expect(mockClient.post).toHaveBeenCalledWith('/virtualization/platforms/vpl_1/disable', {
      revision: 3,
    })

    await enableVirtualizationPlatform('vpl_1', 4, mockClient)
    expect(mockClient.post).toHaveBeenCalledWith('/virtualization/platforms/vpl_1/enable', {
      revision: 4,
    })

    await pollVirtualizationPlatform('vpl_1', mockClient)
    expect(mockClient.post).toHaveBeenCalledWith('/virtualization/platforms/vpl_1/poll', {})

    await deleteVirtualizationPlatform('vpl_1', mockClient)
    expect(mockClient.delete).toHaveBeenCalledWith('/virtualization/platforms/vpl_1')
  })
})
