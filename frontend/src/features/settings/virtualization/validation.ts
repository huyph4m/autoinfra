import { type BadgeTone, looksLikeSecretMaterial } from '../../../shell'
import type { SecretReferenceStatusView } from '../types'
import type {
  PlatformKind,
  PlatformStatus,
  PlatformVisibility,
  ProbeUiState,
  WizardCredentialMode,
} from './types'

export const MIN_POLL_INTERVAL_SECONDS = 60
export const MAX_POLL_INTERVAL_SECONDS = 3600
export const DEFAULT_POLL_INTERVAL_SECONDS = 300

export interface ValidationIssue {
  code: string
  message: string
}

const ENDPOINT_HOST_PORT_RE =
  /^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(?::([0-9]{1,5}))?$/
const CONTROL_CHAR_RE = /[\x00-\x1f\x7f]/
const TENANT_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/
const SECRET_SEGMENT_RE = /^[a-z0-9]+$/
const VERSION_ALIAS_RE = /^v[0-9]+$/

export function validatePlatformName(raw: string): ValidationIssue | null {
  const cleaned = raw.trim()
  if (!cleaned) {
    return {
      code: 'name_required',
      message: 'Enter a display name for this virtualization platform.',
    }
  }
  if (cleaned.length > 100) {
    return {
      code: 'value_too_long',
      message: 'Platform name must be 100 characters or fewer.',
    }
  }
  if (CONTROL_CHAR_RE.test(cleaned)) {
    return {
      code: 'control_characters_forbidden',
      message: 'Platform name must not contain control characters.',
    }
  }
  if (cleaned.toLowerCase().includes('secret://') || looksLikeSecretMaterial(cleaned)) {
    return {
      code: 'secret_value_forbidden',
      message: 'Platform name must not contain secret- or credential-like text.',
    }
  }
  return null
}

/**
 * Browser-side mirror of `cyberrange.providers.esxi.validate_monitor_endpoint` (A4.3, T78 c3).
 * Accepts `host` or `host:port` ONLY — refuses URL scheme, userinfo, path, query, or invalid port.
 */
export function validateMonitorEndpoint(raw: string): ValidationIssue | null {
  const cleaned = raw.trim()
  if (!cleaned) {
    return {
      code: 'endpoint_required',
      message: 'Enter the vCenter IP address or hostname.',
    }
  }
  if (CONTROL_CHAR_RE.test(cleaned) || looksLikeSecretMaterial(cleaned)) {
    return {
      code: 'invalid_endpoint',
      message: 'Endpoint must be host or host:port and must not contain credential material.',
    }
  }
  if (cleaned.includes('://')) {
    return {
      code: 'invalid_endpoint',
      message: 'Enter host or host:port only — do not include a URL scheme such as https://.',
    }
  }
  if (cleaned.includes('@')) {
    return {
      code: 'invalid_endpoint',
      message: 'Enter host or host:port only — do not include user information.',
    }
  }
  if (/[/?#\\]/.test(cleaned)) {
    return {
      code: 'invalid_endpoint',
      message: 'Enter host or host:port only — do not include a URL path or query.',
    }
  }
  const match = ENDPOINT_HOST_PORT_RE.exec(cleaned)
  if (!match) {
    return {
      code: 'invalid_endpoint',
      message: 'Enter a valid host or host:port (for example vcenter.lab.internal or 10.0.0.10:443).',
    }
  }
  const portText = match[2]
  if (portText !== undefined) {
    const port = Number.parseInt(portText, 10)
    if (!Number.isInteger(port) || port < 1 || port > 65535) {
      return {
        code: 'invalid_endpoint',
        message: 'Endpoint port must be between 1 and 65535.',
      }
    }
  }
  return null
}

/**
 * Validates a platform-scoped `secret://` reference (mirrors `reference_segments` &
 * `ConnectionService._check_namespace(ConnectionScope.PLATFORM, ...)`).
 */
export function validatePlatformSecretRef(
  raw: string,
  opts: { allowEmpty?: boolean; fieldLabel?: string } = {},
): ValidationIssue | null {
  const cleaned = raw.trim()
  const label = opts.fieldLabel ?? 'Credential reference'
  if (!cleaned) {
    if (opts.allowEmpty) return null
    return {
      code: 'credential_required',
      message: `Enter or select a secret:// ${label.toLowerCase()}.`,
    }
  }
  if (cleaned.length > 260) {
    return {
      code: 'invalid_secret_ref',
      message: `${label} exceeds the 260-character limit.`,
    }
  }
  if (!cleaned.startsWith('secret://')) {
    return {
      code: 'invalid_secret_ref',
      message: `${label} must start with secret:// (for example secret://vcenter/lab/west).`,
    }
  }
  const body = cleaned.slice('secret://'.length)
  const segments = body.split('/')
  if (!body || segments.some((seg) => !SECRET_SEGMENT_RE.test(seg))) {
    return {
      code: 'invalid_secret_ref',
      message: `${label} segments after secret:// must use lowercase letters and digits only (a-z, 0-9).`,
    }
  }
  const lastSeg = segments[segments.length - 1] ?? ''
  if (VERSION_ALIAS_RE.test(lastSeg)) {
    return {
      code: 'invalid_secret_ref',
      message: `${label} cannot end with a version segment (${lastSeg}).`,
    }
  }
  if (segments[0] === 'tenants') {
    return {
      code: 'tenant_secret_ref_forbidden',
      message: `${label} for a virtualization platform must use a platform namespace outside secret://tenants/...`,
    }
  }
  return null
}

/**
 * Deterministic environment-variable derivation mirroring `cyberrange.providers.esxi.credentials.env_var_names`.
 */
export function envVarNamesForSecretRef(
  raw: string,
): { usernameVariable: string; passwordVariable: string } | null {
  const cleaned = raw.trim()
  if (!cleaned.startsWith('secret://')) return null
  const body = cleaned.slice('secret://'.length)
  const slug = body
    .toUpperCase()
    .replace(/[^A-Z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
  if (!slug) return null
  const base = `CR_SECRET_${slug}`
  return {
    usernameVariable: `${base}_USERNAME`,
    passwordVariable: `${base}_PASSWORD`,
  }
}

export function deriveNewCredentialSecretRef(credentialName: string): string {
  const rawSlug = credentialName
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '')
    .slice(0, 48)
  if (!rawSlug) return ''
  const safeSeg = VERSION_ALIAS_RE.test(rawSlug) ? `cred${rawSlug}` : rawSlug
  return `secret://vcenter/${safeSeg}`
}

export interface NewCredentialInputs {
  credentialName: string
  username: string
  password: string
  confirmPassword: string
}

export interface NewCredentialValidationResult {
  credentialName: ValidationIssue | null
  username: ValidationIssue | null
  password: ValidationIssue | null
  confirmPassword: ValidationIssue | null
  hasError: boolean
  firstError: ValidationIssue | null
}

export function validateNewCredentialFields(
  input: NewCredentialInputs,
): NewCredentialValidationResult {
  let credentialName: ValidationIssue | null = null
  const trimmedName = input.credentialName.trim()
  if (!trimmedName) {
    credentialName = {
      code: 'credential_name_required',
      message: 'Enter a name for this credential.',
    }
  } else if (trimmedName.length > 64) {
    credentialName = {
      code: 'value_too_long',
      message: 'Credential name must be 64 characters or fewer.',
    }
  } else if (CONTROL_CHAR_RE.test(trimmedName)) {
    credentialName = {
      code: 'control_characters_forbidden',
      message: 'Credential name must not contain control characters.',
    }
  } else if (!deriveNewCredentialSecretRef(trimmedName)) {
    credentialName = {
      code: 'invalid_credential_name',
      message: 'Credential name must contain at least one letter or digit.',
    }
  } else if (
    trimmedName.toLowerCase().includes('secret://') ||
    looksLikeSecretMaterial(trimmedName)
  ) {
    credentialName = {
      code: 'secret_value_forbidden',
      message: 'Credential name must be an identifier, not a secret value.',
    }
  }

  let username: ValidationIssue | null = null
  const trimmedUser = input.username.trim()
  if (!trimmedUser) {
    username = {
      code: 'username_required',
      message: 'Enter the vCenter read-only service account user name.',
    }
  } else if (trimmedUser.length > 120) {
    username = {
      code: 'value_too_long',
      message: 'User name must be 120 characters or fewer.',
    }
  } else if (CONTROL_CHAR_RE.test(trimmedUser)) {
    username = {
      code: 'control_characters_forbidden',
      message: 'User name must not contain control characters.',
    }
  }

  let password: ValidationIssue | null = null
  if (!input.password) {
    password = {
      code: 'password_required',
      message: 'Enter the service account password.',
    }
  } else if (CONTROL_CHAR_RE.test(input.password)) {
    password = {
      code: 'control_characters_forbidden',
      message: 'Password must not contain control characters.',
    }
  }

  let confirmPassword: ValidationIssue | null = null
  if (!input.confirmPassword) {
    confirmPassword = {
      code: input.password ? 'password_mismatch' : 'confirm_password_required',
      message: input.password
        ? 'Confirm password does not match password.'
        : 'Confirm the service account password.',
    }
  } else if (input.password !== input.confirmPassword) {
    confirmPassword = {
      code: 'password_mismatch',
      message: 'Passwords do not match.',
    }
  }

  const firstError = credentialName ?? username ?? password ?? confirmPassword
  return {
    credentialName,
    username,
    password,
    confirmPassword,
    hasError: firstError !== null,
    firstError,
  }
}

export function validatePollingInterval(raw: string | number): ValidationIssue | null {
  const str = typeof raw === 'number' ? String(raw) : raw.trim()
  if (!str) {
    return {
      code: 'interval_required',
      message: `Enter a polling interval between ${MIN_POLL_INTERVAL_SECONDS} and ${MAX_POLL_INTERVAL_SECONDS} seconds.`,
    }
  }
  if (!/^-?\d+$/.test(str)) {
    return {
      code: 'invalid_integer',
      message: 'Polling interval must be a whole number of seconds.',
    }
  }
  const num = Number.parseInt(str, 10)
  if (
    !Number.isSafeInteger(num) ||
    num < MIN_POLL_INTERVAL_SECONDS ||
    num > MAX_POLL_INTERVAL_SECONDS
  ) {
    return {
      code: 'out_of_bounds',
      message: `Polling interval must be between ${MIN_POLL_INTERVAL_SECONDS} and ${MAX_POLL_INTERVAL_SECONDS} seconds.`,
    }
  }
  return null
}

export function validateVisibilityTenants(
  visibility: PlatformVisibility,
  sharedWith: readonly string[],
): ValidationIssue | null {
  if (visibility !== 'shared') return null
  if (sharedWith.length === 0) {
    return {
      code: 'shared_tenants_required',
      message: 'Select or enter at least one organisation tenant to share provisioned VMs with.',
    }
  }
  for (const tenant of sharedWith) {
    if (!TENANT_ID_RE.test(tenant.trim())) {
      return {
        code: 'invalid_tenant',
        message: `Invalid tenant identifier "${tenant}". Use letters, digits, dots, underscores, or hyphens.`,
      }
    }
  }
  return null
}

export interface ProbeFingerprintInput {
  kind: PlatformKind | ''
  endpoint: string
  tlsVerify: boolean
  caRef: string
  credentialMode: WizardCredentialMode
  credentialRef: string
  refUsername: string
  newCredentialName: string
  newUsername: string
  newPassword: string
  newConfirmPassword: string
}

/**
 * Canonical fingerprint of every Step 2 value that participates in connection probing (T78 c3).
 * Never logs or persists raw password characters: hashes length + code units deterministically in memory.
 */
function maskDigest(secret: string): string {
  let h1 = 0x811c9dc5
  let h2 = 0x01000193
  for (let i = 0; i < secret.length; i += 1) {
    const ch = secret.charCodeAt(i)
    h1 = Math.imul(h1 ^ ch, 0x01000193) >>> 0
    h2 = Math.imul(h2 ^ (ch + i), 0x85ebca6b) >>> 0
  }
  return `${secret.length}:${h1.toString(16)}:${h2.toString(16)}`
}

export function computeProbeFingerprint(input: ProbeFingerprintInput): string {
  const effectiveCa = input.tlsVerify ? input.caRef.trim() : ''
  if (input.credentialMode === 'new') {
    return JSON.stringify([
      input.kind,
      input.endpoint.trim(),
      input.tlsVerify,
      effectiveCa,
      'new',
      input.newCredentialName.trim(),
      input.newUsername.trim(),
      maskDigest(input.newPassword),
      maskDigest(input.newConfirmPassword),
    ])
  }
  return JSON.stringify([
    input.kind,
    input.endpoint.trim(),
    input.tlsVerify,
    effectiveCa,
    'reference',
    input.credentialRef.trim(),
    input.refUsername.trim(),
  ])
}

export interface SecretRefResolutionInfo {
  state: 'resolved' | 'unresolved' | 'unverified' | 'invalid'
  label: string
  tone: BadgeTone
  detail: string
}

export function resolveSecretRefStatus(
  rawRef: string,
  knownRefs: readonly SecretReferenceStatusView[],
  probeState: ProbeUiState | null,
  currentFingerprint: string,
): SecretRefResolutionInfo | null {
  const cleaned = rawRef.trim()
  if (!cleaned) return null

  const issue = validatePlatformSecretRef(cleaned)
  if (issue) {
    return {
      state: 'invalid',
      label: 'Unresolved',
      tone: 'danger',
      detail: issue.message,
    }
  }

  if (probeState && probeState.fingerprint === currentFingerprint) {
    const unresolvedCodes = new Set([
      'credential_unresolved',
      'secret_unresolved',
      'invalid_secret_ref',
    ])
    if (probeState.kind === 'passed') {
      return {
        state: 'resolved',
        label: 'Resolved',
        tone: 'success',
        detail: 'Verified by connection probe.',
      }
    }
    if (unresolvedCodes.has(probeState.code)) {
      return {
        state: 'unresolved',
        label: 'Unresolved',
        tone: 'danger',
        detail: 'The secret store could not resolve this reference.',
      }
    }
    return {
      state: 'resolved',
      label: 'Resolved',
      tone: 'success',
      detail: 'Reference resolved in the secret store.',
    }
  }

  const known = knownRefs.find((r) => r.ref === cleaned)
  if (known) {
    return known.resolved
      ? {
          state: 'resolved',
          label: 'Resolved',
          tone: 'success',
          detail: 'Active reference resolves in the configured secret store.',
        }
      : {
          state: 'unresolved',
          label: 'Unresolved',
          tone: 'danger',
          detail: 'Supplying environment variables or secret files are not currently set.',
        }
  }

  return {
    state: 'unverified',
    label: 'Pending probe',
    tone: 'info',
    detail: 'Run Test connection to verify that the secret store resolves this reference.',
  }
}

/**
 * Pick a unique, secret-screen-safe connection name in `*platform*` scope so deleting a
 * monitor-only platform and re-adding one with the same display name never collides.
 */
export function pickUniqueConnectionName(
  platformName: string,
  existingNames: readonly string[],
): string {
  const taken = new Set(existingNames.map((n) => n.trim().toLowerCase()))
  const cleanBase = platformName.trim().slice(0, 76) || 'vcenter-platform'
  const primary = `${cleanBase} monitoring`
  if (!taken.has(primary.toLowerCase())) return primary
  for (let idx = 2; idx <= 999; idx += 1) {
    const candidate = `${cleanBase} monitoring ${idx}`
    if (!taken.has(candidate.toLowerCase())) return candidate
  }
  return `${cleanBase.slice(0, 64)} monitoring ${Date.now()}`
}

export function platformStatusTone(status: PlatformStatus): BadgeTone {
  switch (status) {
    case 'ok':
      return 'success'
    case 'stale':
    case 'not_opted_in':
      return 'warning'
    case 'unreachable':
    case 'auth_failed':
      return 'danger'
    case 'no_data':
      return 'info'
    case 'disabled':
    default:
      return 'neutral'
  }
}

export function platformStatusLabel(status: PlatformStatus): string {
  switch (status) {
    case 'ok':
      return 'OK'
    case 'stale':
      return 'Stale'
    case 'unreachable':
      return 'Unreachable'
    case 'auth_failed':
      return 'Auth failed'
    case 'not_opted_in':
      return 'Not opted in'
    case 'disabled':
      return 'Disabled'
    case 'no_data':
      return 'No data'
    default:
      return status
  }
}

export function platformKindLabel(kind: PlatformKind): string {
  return kind === 'vcenter' ? 'VMware vCenter' : 'Simulated provider'
}
