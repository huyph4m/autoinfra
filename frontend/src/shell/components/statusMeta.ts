/**
 * Status vocabulary (UX-AUDIT §9.9): every domain enum maps to a tone family, an emphasis and
 * an icon so no status is ever colour-only. `sim` (Simulated) and `real` ("Live infra") are
 * per-object disclosures (A4.4); evidence uses validity words only, never pass/fail.
 */

export type BadgeTone = 'success' | 'warning' | 'danger' | 'info' | 'neutral' | 'sim' | 'real'
export type BadgeEmphasis = 'subtle' | 'solid' | 'outline'

export interface StatusMeta {
  tone: BadgeTone
  emphasis: BadgeEmphasis
  icon: string
  /** Transitional states show a live pulse instead of a static glyph. */
  live?: boolean
}

type Entry = [BadgeTone, string, BadgeEmphasis?, boolean?]

const STATUS_MAP: Readonly<Record<string, Entry>> = {
  // Range / instance lifecycle
  draft: ['neutral', 'circle-dashed'],
  scheduled: ['neutral', 'clock'],
  suspended: ['neutral', 'pause-circle'],
  archived: ['neutral', 'archive'],
  launching: ['info', 'spinner'],
  validating: ['info', 'spinner'],
  provisioning: ['info', 'spinner'],
  configuring: ['info', 'spinner'],
  readiness_verification: ['info', 'spinner'],
  resetting: ['info', 'spinner'],
  teardown: ['info', 'spinner'],
  tearing_down: ['info', 'spinner'],
  active: ['success', 'check-circle'],
  waiting_for_approval: ['warning', 'clock'],
  expiring: ['warning', 'clock'],
  degraded: ['warning', 'alert-triangle'],
  invalid: ['danger', 'x-circle', 'outline'],
  stopped: ['danger', 'x-octagon', 'solid'],

  // Runs
  planned: ['info', 'circle-dot'],
  ready: ['info', 'circle-dot'],
  executing: ['info', 'activity', 'subtle', true],
  collecting: ['info', 'spinner'],
  scoring: ['info', 'spinner'],
  cleaning: ['neutral', 'spinner'],
  closed: ['neutral', 'stop-circle'],
  approved: ['success', 'check-circle', 'outline'],
  completed: ['neutral', 'check-circle'],
  quarantined: ['danger', 'lock', 'solid'],

  // Approvals, reservations, jobs, workflow steps
  pending: ['neutral', 'clock'],
  expired: ['neutral', 'clock'],
  rejected: ['danger', 'x-circle'],
  revoked: ['danger', 'x-circle', 'outline'],
  held: ['info', 'reservations'],
  released: ['neutral', 'check'],
  queued: ['neutral', 'clock'],
  running: ['info', 'spinner'],
  succeeded: ['success', 'check-circle'],
  failed: ['danger', 'x-circle', 'solid'],
  compensating: ['warning', 'spinner'],
  compensated: ['warning', 'check'],
  timed_out: ['danger', 'clock', 'solid'],
  compensation_failed: ['danger', 'x-octagon', 'solid'],
  requested: ['warning', 'clock'],
  provisioned: ['info', 'circle-dot'],
  teardown_incomplete: ['danger', 'alert-triangle'],

  // Safety class
  standard_training: ['neutral', 'shield'],
  controlled_validation: ['info', 'shield'],
  live_fire_poc: ['warning', 'shield'],
  prohibited: ['danger', 'x-octagon', 'solid'],

  // Evidence validity (never pass/fail)
  valid: ['success', 'shield-check'],
  partial: ['warning', 'alert-triangle'],
  superseded: ['neutral', 'history'],

  // Resolution, policy, scenario/definition review
  resolved: ['success', 'check-circle'],
  needs_authoring: ['warning', 'edit'],
  allow: ['success', 'check-circle'],
  approval_required: ['warning', 'clock'],
  denied: ['warning', 'x-circle'],
  deny: ['danger', 'x-circle'],
  in_review: ['warning', 'clock'],
  deprecated: ['neutral', 'archive'],
  unapproved: ['warning', 'alert-triangle'],
  digest_mismatch: ['danger', 'x-octagon'],
  published: ['success', 'check-circle'],
  unpublished: ['neutral', 'circle-dashed'],

  // Users, connections, health, settings
  invited: ['info', 'clock'],
  disabled: ['neutral', 'circle'],
  enabled: ['success', 'check-circle'],
  healthy: ['success', 'check-circle'],
  ok: ['success', 'check-circle'],
  unknown: ['neutral', 'circle-dashed'],
  maintenance: ['info', 'wrench'],
  warn: ['warning', 'alert-triangle'],
  warning: ['warning', 'alert-triangle'],
  down: ['danger', 'x-circle'],
  refuse: ['danger', 'x-circle'],
  error: ['danger', 'x-circle'],

  // Virtualization polls, hosts, VMs, IPAM
  stale: ['warning', 'clock'],
  unreachable: ['danger', 'unlink'],
  auth_failed: ['danger', 'lock'],
  not_opted_in: ['neutral', 'circle'],
  no_data: ['neutral', 'circle-dashed'],
  no_platforms: ['neutral', 'circle-dashed'],
  monitoring_off: ['neutral', 'circle'],
  connected: ['success', 'check-circle'],
  disconnected: ['danger', 'unlink'],
  not_responding: ['danger', 'alert-triangle'],
  powered_on: ['success', 'check-circle'],
  powered_off: ['neutral', 'stop-circle'],
  stand_by: ['neutral', 'pause-circle'],
  not_running: ['warning', 'alert-triangle'],
  not_installed: ['neutral', 'circle'],
  used: ['success', 'check-circle'],
  reserved: ['warning', 'reservations'],
  transient: ['info', 'spinner'],
  available: ['neutral', 'circle'],
  conflict: ['danger', 'x-circle'],
  ignored: ['neutral', 'circle'],

  // Disclosure
  simulated: ['sim', 'hatch'],
  live_infra: ['real', 'server'],
  real: ['real', 'server'],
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
  ok: 'OK',
}

const FALLBACK: StatusMeta = { tone: 'neutral', emphasis: 'subtle', icon: 'circle' }

function normalize(status: string): string {
  return String(status ?? '')
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, '_')
}

/** Full §9.9 metadata for a status value; unknown values are neutral (never implied healthy). */
export function resolveStatusMeta(status: string, explicitTone?: BadgeTone): StatusMeta {
  const entry = STATUS_MAP[normalize(status)]
  const base: StatusMeta = entry
    ? { tone: entry[0], icon: entry[1], emphasis: entry[2] ?? 'subtle', live: entry[3] ?? false }
    : FALLBACK
  if (!explicitTone || explicitTone === base.tone) return base
  const toneIcon: Record<BadgeTone, string> = {
    success: 'check-circle',
    warning: 'alert-triangle',
    danger: 'x-circle',
    info: 'info',
    neutral: 'circle',
    sim: 'hatch',
    real: 'server',
  }
  return { tone: explicitTone, emphasis: 'subtle', icon: entry ? base.icon : toneIcon[explicitTone] }
}

export function resolveBadgeTone(status: string, explicitTone?: BadgeTone): BadgeTone {
  if (explicitTone) return explicitTone
  return resolveStatusMeta(status).tone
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

/** Sentence-case label for new screens (§9.11), e.g. `waiting_for_approval` → "Waiting for approval". */
export function formatStatusSentence(status: string): string {
  const words = formatBadgeLabel(status).split(' ')
  return words
    .map((w, i) => (i === 0 || w === w.toUpperCase() ? w : w.toLowerCase()))
    .join(' ')
}
