export type BadgeTone = 'success' | 'warning' | 'danger' | 'info' | 'neutral'

const TONE_MAP: Readonly<Record<string, BadgeTone>> = {
  // Lifecycle & Operational success
  active: 'success',
  running: 'success',
  ready: 'success',
  healthy: 'success',
  approved: 'success',
  succeeded: 'success',
  valid: 'success',
  enabled: 'success',
  connected: 'success',
  standard_training: 'success',

  // In-progress / informational
  provisioning: 'info',
  configuring: 'info',
  readiness_verification: 'info',
  launching: 'info',
  scheduled: 'info',
  planned: 'info',
  executing: 'info',
  collecting: 'info',
  scoring: 'info',
  cleaning: 'info',
  validating: 'info',
  resetting: 'info',
  in_review: 'info',
  invited: 'info',
  controlled_validation: 'warning',

  // Degraded / caution
  degraded: 'warning',
  expiring: 'warning',
  waiting_for_approval: 'warning',
  suspended: 'warning',
  maintenance: 'warning',
  partial: 'warning',
  warning: 'warning',
  live_fire_poc: 'danger',

  // Failure / terminal stop / prohibited
  failed: 'danger',
  down: 'danger',
  invalid: 'danger',
  stopped: 'danger',
  error: 'danger',
  prohibited: 'danger',
  quarantined: 'danger',
  revoked: 'danger',
  rejected: 'danger',

  // Neutral / inactive
  draft: 'neutral',
  archived: 'neutral',
  closed: 'neutral',
  teardown: 'neutral',
  deprecated: 'neutral',
  disabled: 'neutral',
  unknown: 'neutral',
  pending: 'neutral',
}

const SPECIAL_ACRONYMS: Readonly<Record<string, string>> = {
  poc: 'POC',
  vpn: 'VPN',
  iac: 'IaC',
  dut: 'DUT',
  ids: 'IDS',
  ips: 'IPS',
  ngfw: 'NGFW',
  edr: 'EDR',
  waf: 'WAF',
  vm: 'VM',
}

export function resolveBadgeTone(status: string, explicitTone?: BadgeTone): BadgeTone {
  if (explicitTone) return explicitTone
  const normalized = String(status ?? '')
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, '_')
  return TONE_MAP[normalized] ?? 'neutral'
}

export function formatBadgeLabel(status: string, explicitLabel?: string): string {
  if (explicitLabel && explicitLabel.trim()) return explicitLabel.trim()
  const cleaned = String(status ?? '').trim()
  if (!cleaned) return 'Unknown'
  return cleaned
    .split(/[\s_-]+/)
    .filter(Boolean)
    .map((word) => {
      const lower = word.toLowerCase()
      if (SPECIAL_ACRONYMS[lower]) return SPECIAL_ACRONYMS[lower]
      return lower.charAt(0).toUpperCase() + lower.slice(1)
    })
    .join(' ')
}
