import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { describe, expect, it } from 'vitest'
import {
  type JsonSchemaSubset,
  SchemaForm,
  UnsupportedSchemaError,
  assertSupportedSchema,
  extractSchemaDefaults,
  patternIsSafe,
  validateAgainstSchema,
} from '../../../src/shell'

describe('JSON Schema subset validator and SchemaForm (Criterion 4)', () => {
  const switchSchema: JsonSchemaSubset = {
    type: 'object',
    properties: {
      hostname: { type: 'string', format: 'hostname', title: 'Host name', description: 'DNS label' },
      mtu: { type: 'integer', minimum: 576, maximum: 9216, default: 1500, title: 'MTU' },
      spanning_tree: { type: 'boolean', default: true, title: 'Spanning Tree' },
      mode: { type: 'string', enum: ['access', 'trunk'], default: 'access' },
      vlans: {
        type: 'array',
        minItems: 1,
        maxItems: 4,
        items: { type: 'integer', minimum: 1, maximum: 4094 },
      },
      syslog: {
        type: 'object',
        properties: {
          collector: { type: 'string', format: 'ipv4' },
          subnet: { type: 'string', format: 'cidr' },
        },
        required: ['collector'],
      },
    },
    required: ['hostname'],
    additionalProperties: false,
  }

  it('extracts defaults and validates supported types, formats, bounds, arrays, and nested objects', () => {
    const defaults = extractSchemaDefaults(switchSchema)
    expect(defaults).toEqual({
      mode: 'access',
      mtu: 1500,
      spanning_tree: true,
    })

    // Missing required `hostname` fails validation
    const missingIssues = validateAgainstSchema(switchSchema, defaults, '', { rootObject: true })
    expect(missingIssues).toEqual([{ path: 'hostname', reason: 'required' }])

    // Valid complete payload passes with zero issues
    const validPayload = {
      ...defaults,
      hostname: 'sw-core-01.acme.internal',
      vlans: [10, 20],
      syslog: {
        collector: '10.20.30.40',
        subnet: '10.20.30.0/24',
      },
    }
    expect(validateAgainstSchema(switchSchema, validPayload, '', { rootObject: true })).toEqual([])

    // Invalid bounds, format, enum, and additionalProperties are caught without echoing user values
    const badPayload = {
      hostname: '-bad_host!',
      mtu: 99999,
      spanning_tree: 'yes',
      mode: 'invalid-mode',
      vlans: [5000],
      syslog: {
        collector: '999.1.1.1',
        subnet: '10.0.0.0/99',
      },
      undeclared_field: 1,
    }
    const badIssues = validateAgainstSchema(switchSchema, badPayload, '', { rootObject: true })
    const paths = badIssues.map((i) => i.path)
    expect(paths).toContain('hostname')
    expect(paths).toContain('mtu')
    expect(paths).toContain('spanning_tree')
    expect(paths).toContain('mode')
    expect(paths).toContain('vlans[0]')
    expect(paths).toContain('syslog.collector')
    expect(paths).toContain('syslog.subnet')
    expect(paths).toContain('undeclared_field')
    expect(JSON.stringify(badIssues)).not.toContain('-bad_host!')
  })

  it('allows opaque secret:// references and rejects raw key material (Invariants 8 & 13)', () => {
    const connSchema: JsonSchemaSubset = {
      type: 'object',
      properties: {
        endpoint: { type: 'string', format: 'uri' },
        ipv6_addr: { type: 'string', format: 'ipv6' },
        credential_ref: { type: 'string', pattern: '^secret://[A-Za-z0-9_./-]+$' },
      },
      required: ['endpoint', 'credential_ref'],
    }

    expect(
      validateAgainstSchema(connSchema, {
        endpoint: 'https://vcenter.lab.internal:443',
        ipv6_addr: '2001:db8::1',
        credential_ref: 'secret://tenants/acme/vcenter-prod',
      }),
    ).toEqual([])

    const pemAttempt = '-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA...'
    const secretIssues = validateAgainstSchema(connSchema, {
      endpoint: 'https://vcenter.lab.internal:443',
      credential_ref: pemAttempt,
    })
    expect(secretIssues[0].reason).toMatch(/raw key material is forbidden/)
    expect(JSON.stringify(secretIssues)).not.toContain('MIIEpAIBAAKCAQEA')
  })

  it('enforces safe regular expression patterns and rejects catastrophic backtracking patterns', () => {
    expect(patternIsSafe('^[a-z0-9-]{1,63}$')).toBe(true)
    expect(patternIsSafe('(a+)+$')).toBe(false)
    expect(patternIsSafe('(?=foo)bar')).toBe(false)

    const unsafePatternSchema: JsonSchemaSubset = {
      type: 'object',
      properties: {
        tag: { type: 'string', pattern: '(a+)+$' },
      },
    }
    const issues = validateAgainstSchema(unsafePatternSchema, { tag: 'aaaa' })
    expect(issues).toEqual([{ path: 'tag', reason: 'cannot be checked against an unsafe pattern' }])
  })

  it('rejects unsupported JSON Schema keywords, types, formats, and excessive nesting at test/mount time', async () => {
    for (const badKeyword of ['$ref', 'oneOf', 'anyOf', 'allOf', 'not', 'patternProperties', 'if']) {
      expect(() =>
        assertSupportedSchema({
          type: 'object',
          [badKeyword]: {},
        }),
      ).toThrow(UnsupportedSchemaError)
    }

    expect(() =>
      assertSupportedSchema({
        type: 'null' as any,
      }),
    ).toThrow(/unsupported schema type/)

    expect(() =>
      assertSupportedSchema({
        type: 'string',
        format: 'email' as any,
      }),
    ).toThrow(/unsupported schema format/)

    // Mounting SchemaForm with an unsupported keyword fails immediately
    const badSchema = {
      type: 'object',
      properties: {
        x: { type: 'string' },
      },
      oneOf: [{ required: ['x'] }],
    } as unknown as JsonSchemaSubset

    const app = createSSRApp(SchemaForm, { schema: badSchema, modelValue: {} })
    app.config.warnHandler = () => {}
    await expect(renderToString(app)).rejects.toThrow(UnsupportedSchemaError)
  })

  it('renders all supported field types and inline validation alerts cleanly in SchemaForm.vue', async () => {
    const html = await renderToString(
      createSSRApp(SchemaForm, {
        schema: switchSchema,
        modelValue: {
          hostname: '',
          mtu: 1500,
          spanning_tree: true,
          mode: 'trunk',
          vlans: [100],
          syslog: { collector: '10.0.0.5' },
        },
      }),
    )
    expect(html).toContain('data-testid="schema-form"')
    expect(html).toContain('data-testid="schema-field-hostname"')
    expect(html).toContain('data-testid="schema-error-hostname"')
    expect(html).toContain('required')
    expect(html).toContain('data-testid="schema-field-mtu"')
    expect(html).toContain('data-testid="schema-field-spanning_tree"')
    expect(html).toContain('data-testid="schema-field-mode"')
    expect(html).toContain('data-testid="schema-array-vlans"')
    expect(html).toContain('data-testid="schema-object-syslog"')
  })
})
