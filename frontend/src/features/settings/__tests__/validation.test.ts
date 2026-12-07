import { describe, expect, it } from 'vitest'
import type { SettingItemView } from '../types'
import {
  applyBadgeMeta,
  buildReadOnlyExplanation,
  createDraftValue,
  formatSettingValue,
  sourceBadgeMeta,
  validateSettingDraft,
  valuesEqual,
} from '../validation'

function makeItem(overrides: Partial<SettingItemView>): SettingItemView {
  return {
    key: 'job_workers',
    settings_field: 'job_workers',
    sub_fields: [],
    section: 'PLATFORM CONFIGURATION',
    page: 'API & jobs',
    page_id: 'api-jobs',
    label: 'Background job worker threads',
    description: 'Maximum concurrent worker threads',
    value_type: 'integer',
    bounds: {
      minimum: 1,
      exclusive_minimum: null,
      maximum: 64,
      choices: [],
      unit: null,
      pattern: null,
      properties: null,
      summary: '1 to 64',
    },
    default: 4,
    source_variables: [],
    apply: 'restart',
    editable: true,
    sensitive: false,
    warning: null,
    read_only_reason: null,
    effective_value: 4,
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
    ...overrides,
  }
}

describe('T73 catalog bounds validation & formatting (c2, c3, c4, c7)', () => {
  it('validates integer minimum, maximum, and rejects decimals or non-numbers', () => {
    const item = makeItem({})
    expect(validateSettingDraft(item, '16')).toEqual({ valid: true, normalized: 16 })
    expect(validateSettingDraft(item, '0')).toMatchObject({ valid: false, code: 'out_of_bounds' })
    expect(validateSettingDraft(item, '65')).toMatchObject({ valid: false, code: 'out_of_bounds' })
    expect(validateSettingDraft(item, '4.5')).toMatchObject({
      valid: false,
      code: 'invalid_integer',
    })
    expect(validateSettingDraft(item, 'abc')).toMatchObject({
      valid: false,
      code: 'invalid_integer',
    })
  })

  it('validates number exclusive_minimum and maximum', () => {
    const item = makeItem({
      key: 'health_period_seconds',
      label: 'Health check period',
      value_type: 'number',
      bounds: {
        minimum: null,
        exclusive_minimum: 0,
        maximum: 3600,
        choices: [],
        unit: 's',
        pattern: null,
        properties: null,
        summary: 'Above 0, up to 3600 s',
      },
      effective_value: 5,
    })
    expect(validateSettingDraft(item, '0')).toMatchObject({ valid: false, code: 'out_of_bounds' })
    expect(validateSettingDraft(item, '-1')).toMatchObject({ valid: false, code: 'out_of_bounds' })
    expect(validateSettingDraft(item, '3600.5')).toMatchObject({
      valid: false,
      code: 'out_of_bounds',
    })
    expect(validateSettingDraft(item, '2.5')).toEqual({ valid: true, normalized: 2.5 })
  })

  it('validates choice, endpoint pattern, and secret_ref while blocking raw secret material', () => {
    const choiceItem = makeItem({
      key: 'job_executor',
      value_type: 'choice',
      bounds: {
        minimum: null,
        exclusive_minimum: null,
        maximum: null,
        choices: ['thread', 'inline'],
        unit: null,
        pattern: null,
        properties: null,
        summary: 'thread, inline',
      },
    })
    expect(validateSettingDraft(choiceItem, 'inline')).toEqual({
      valid: true,
      normalized: 'inline',
    })
    expect(validateSettingDraft(choiceItem, 'multiprocess')).toMatchObject({
      valid: false,
      code: 'invalid_choice',
    })

    const secretRefItem = makeItem({
      key: 'signing_key_ref',
      label: 'Run-manifest signing key reference',
      value_type: 'secret_ref',
      sensitive: true,
      bounds: {
        minimum: null,
        exclusive_minimum: null,
        maximum: null,
        choices: [],
        unit: null,
        pattern: '^secret://[a-z0-9][a-z0-9._/-]{0,254}$',
        properties: null,
        summary: 'A secret:// reference',
      },
    })
    expect(validateSettingDraft(secretRefItem, 'secret://runs/api/custom-key')).toEqual({
      valid: true,
      normalized: 'secret://runs/api/custom-key',
    })
    expect(validateSettingDraft(secretRefItem, 'SuperSecretPassword123!')).toMatchObject({
      valid: false,
      code: 'invalid_secret_ref',
    })
    expect(validateSettingDraft(secretRefItem, 'secret://UPPERCASE')).toMatchObject({
      valid: false,
      code: 'invalid_secret_ref',
    })
  })

  it('validates structured object properties and tenant_quotas grid rows', () => {
    const objItem = makeItem({
      key: 'virtualization_issue_thresholds',
      label: 'Virtualization issue thresholds',
      value_type: 'object',
      bounds: {
        minimum: null,
        exclusive_minimum: null,
        maximum: null,
        choices: [],
        unit: null,
        pattern: null,
        properties: {
          host_cpu_percent: { type: 'integer', minimum: 1, maximum: 100, unit: '%' },
          host_memory_percent: { type: 'integer', minimum: 1, maximum: 100, unit: '%' },
          datastore_used_percent: { type: 'integer', minimum: 1, maximum: 100, unit: '%' },
        },
        summary: '1 to 100 % each',
      },
      effective_value: {
        host_cpu_percent: 90,
        host_memory_percent: 90,
        datastore_used_percent: 85,
      },
    })

    const draft = createDraftValue(objItem) as Record<string, string>
    expect(draft).toEqual({
      host_cpu_percent: '90',
      host_memory_percent: '90',
      datastore_used_percent: '85',
    })
    expect(validateSettingDraft(objItem, { ...draft, host_cpu_percent: '105' })).toMatchObject({
      valid: false,
      code: 'out_of_bounds',
    })
    expect(validateSettingDraft(objItem, { ...draft, host_cpu_percent: '80' })).toEqual({
      valid: true,
      normalized: {
        host_cpu_percent: 80,
        host_memory_percent: 90,
        datastore_used_percent: 85,
      },
    })

    const quotaItem = makeItem({
      key: 'tenant_quotas',
      label: 'Per-tenant concurrent resource quotas',
      value_type: 'tenant_quotas',
      effective_value: {
        acme: {
          vcpu: 50,
          memory_mb: 65536,
          storage_gb: 500,
          physical_duts: 0,
          generator_ports: 0,
          licenses: 0,
          access_grants: 5,
        },
      },
    })
    const quotaRows = createDraftValue(quotaItem)
    expect(validateSettingDraft(quotaItem, quotaRows)).toEqual({
      valid: true,
      normalized: quotaItem.effective_value,
    })

    // Duplicate tenant name rejected
    const dupRows = [
      ...(quotaRows as unknown[]),
      ...(quotaRows as unknown[]),
    ]
    expect(validateSettingDraft(quotaItem, dupRows)).toMatchObject({
      valid: false,
      code: 'duplicate_tenant',
    })
  })

  it('maps source/apply badges, read-only explanations, and safe display formatting', () => {
    expect(sourceBadgeMeta('default').label).toBe('Default')
    expect(sourceBadgeMeta('environment').label).toBe('Environment')
    expect(sourceBadgeMeta('settings').label).toBe('Settings')

    expect(applyBadgeMeta('live').label).toBe('Live')
    expect(applyBadgeMeta('restart').label).toBe('Restart required')
    expect(applyBadgeMeta('deployment').label).toBe('Deployment only')

    const deployItem = makeItem({
      key: 'data_dir',
      label: 'Data directory',
      value_type: 'path',
      apply: 'deployment',
      editable: false,
      can_edit: false,
      source_variables: ['CYBERRANGE_DATA_DIR'],
      read_only_reason: 'Deployment-only setting; configure via CYBERRANGE_DATA_DIR.',
      effective_value: null,
    })
    expect(buildReadOnlyExplanation(deployItem, true)).toContain('CYBERRANGE_DATA_DIR')
    expect(formatSettingValue(deployItem, null)).toBe('Default (unset)')

    const multiVarReadOnly = makeItem({
      key: 'secret_values',
      value_type: 'status',
      apply: 'deployment',
      editable: false,
      can_edit: false,
      source_variables: [
        'CR_SECRET_<REF>_USERNAME',
        'CR_SECRET_<REF>_PASSWORD',
        'CR_SECRET_DIR',
      ],
      read_only_reason: 'Resolved from mounted files in CR_SECRET_DIR.',
    })
    const multiExplanation = buildReadOnlyExplanation(multiVarReadOnly, true)!
    expect(multiExplanation).toContain('CR_SECRET_<REF>_USERNAME')
    expect(multiExplanation).toContain('CR_SECRET_<REF>_PASSWORD')
    expect(multiExplanation).toContain('CR_SECRET_DIR')

    const viewerEditableItem = makeItem({ can_edit: false })
    expect(buildReadOnlyExplanation(viewerEditableItem, false)).toContain('settings.manage')

    expect(valuesEqual({ a: 1, b: 2 }, { b: 2, a: 1 })).toBe(true)
    expect(valuesEqual({ a: 1, b: 2 }, { b: 3, a: 1 })).toBe(false)
  })
})
