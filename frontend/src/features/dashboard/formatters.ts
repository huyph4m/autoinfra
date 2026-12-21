import type {
  DashboardProvisionedVmView,
  QuotaDimensionsView,
  TenantCapacityQuotaView,
} from './types'

const FULL_INTEGER = new Intl.NumberFormat('en-US', {
  maximumFractionDigits: 0,
})

const COMPACT_INTEGER = new Intl.NumberFormat('en-US', {
  notation: 'compact',
  maximumFractionDigits: 1,
})

/** Format an integer count cleanly with grouping separators (e.g. `10,000`). */
export function formatCount(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '0'
  return FULL_INTEGER.format(Math.max(0, Math.trunc(value)))
}

/** Format large counts in compact form (`10K`, `1.2M`) while keeping exact `< 10,000` numbers untouched. */
export function formatCompactCount(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '0'
  const clean = Math.max(0, Math.trunc(value))
  if (clean < 10_000) return FULL_INTEGER.format(clean)
  return COMPACT_INTEGER.format(clean)
}

/** Format an ISO-8601 UTC timestamp deterministically for dense operational tables. */
export function formatUtcTimestamp(iso: string | null | undefined): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toISOString().replace('T', ' ').replace(/\.\d{3}Z$/, ' UTC').replace(/Z$/, ' UTC')
}

/** Format a window in seconds into a concise human label (e.g. `15m`, `1h`, `45s`). */
export function formatWindowSeconds(seconds: number | null | undefined): string {
  if (!seconds || !Number.isFinite(seconds) || seconds <= 0) return '0s'
  const whole = Math.round(seconds)
  if (whole % 3600 === 0) return `${whole / 3600}h`
  if (whole % 60 === 0) return `${whole / 60}m`
  return `${whole}s`
}

/** Format memory in MB to readable MB / GB / TB units. */
export function formatMemoryMb(memoryMb: number | null | undefined): string {
  if (memoryMb === null || memoryMb === undefined || !Number.isFinite(memoryMb) || memoryMb <= 0) {
    return '0 MB'
  }
  if (memoryMb >= 1_048_576) {
    const tb = memoryMb / 1_048_576
    return `${Number.isInteger(tb) ? tb : tb.toFixed(1)} TB`
  }
  if (memoryMb >= 1024) {
    const gb = memoryMb / 1024
    return `${Number.isInteger(gb) ? FULL_INTEGER.format(gb) : gb.toFixed(1)} GB`
  }
  return `${FULL_INTEGER.format(Math.round(memoryMb))} MB`
}

/** Format storage in GB to readable GB / TB units. */
export function formatStorageGb(storageGb: number | null | undefined): string {
  if (storageGb === null || storageGb === undefined || !Number.isFinite(storageGb) || storageGb <= 0) {
    return '0 GB'
  }
  if (storageGb >= 1024) {
    const tb = storageGb / 1024
    return `${Number.isInteger(tb) ? FULL_INTEGER.format(tb) : tb.toFixed(1)} TB`
  }
  return `${FULL_INTEGER.format(Math.round(storageGb))} GB`
}

function formatScaledUnit(val: number, suffix: string): string {
  if (Number.isInteger(val)) {
    return `${FULL_INTEGER.format(val)} ${suffix}`
  }
  const rounded = Number(val.toFixed(1))
  if (Number.isInteger(rounded)) {
    return `${FULL_INTEGER.format(rounded)} ${suffix}`
  }
  return `${rounded.toFixed(1)} ${suffix}`
}

/** Format storage in bytes to readable B / KB / MB / GB / TB units (`—` when null/unknown). */
export function formatStorageBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) {
    return '—'
  }
  if (bytes <= 0) {
    return '0 B'
  }
  const tb = 1024 ** 4
  const gb = 1024 ** 3
  const mb = 1024 ** 2
  const kb = 1024
  if (bytes >= tb) return formatScaledUnit(bytes / tb, 'TB')
  if (bytes >= gb) return formatScaledUnit(bytes / gb, 'GB')
  if (bytes >= mb) return formatScaledUnit(bytes / mb, 'MB')
  if (bytes >= kb) return formatScaledUnit(bytes / kb, 'KB')
  return `${FULL_INTEGER.format(Math.round(bytes))} B`
}

/** Format CPU frequency in MHz to readable MHz / GHz (`—` when null/unknown). */
export function formatCpuMhz(mhz: number | null | undefined): string {
  if (mhz === null || mhz === undefined || !Number.isFinite(mhz)) {
    return '—'
  }
  if (mhz <= 0) {
    return '0 MHz'
  }
  if (mhz >= 1000) {
    return formatScaledUnit(mhz / 1000, 'GHz')
  }
  return `${FULL_INTEGER.format(Math.round(mhz))} MHz`
}

/** Format a percentage measurement cleanly (`42%`, `42.5%`, or `—` when null/unknown). */
export function formatPercentValue(pct: number | null | undefined): string {
  if (pct === null || pct === undefined || !Number.isFinite(pct)) {
    return '—'
  }
  const rounded = Math.round(Math.max(0, pct) * 10) / 10
  return Number.isInteger(rounded) ? `${rounded}%` : `${rounded.toFixed(1)}%`
}

/** Format host uptime or VM running duration in seconds (`61d`, `2h 15m`, `45m`, `12s`, `0s`, or `—`). */
export function formatDurationSeconds(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) {
    return '—'
  }
  const total = Math.floor(seconds)
  if (total === 0) return '0s'

  const days = Math.floor(total / 86_400)
  const hours = Math.floor((total % 86_400) / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const secs = total % 60

  if (days > 0) {
    return hours > 0 ? `${days}d ${hours}h` : `${days}d`
  }
  if (hours > 0) {
    return minutes > 0 ? `${hours}h ${minutes}m` : `${hours}h`
  }
  if (minutes > 0) {
    return secs > 0 ? `${minutes}m ${secs}s` : `${minutes}m`
  }
  return `${secs}s`
}

/** Format platform kind label per Amendment A4.4 / A4.5 and Decision D21. */
export function formatPlatformKind(kind: string | null | undefined): string {
  const normalized = String(kind ?? '').trim().toLowerCase()
  if (normalized === 'vcenter') return 'vCenter'
  if (normalized === 'simulated') return 'Simulated'
  return kind?.trim() || 'Platform'
}

/** Build per-platform Virtualization dashboard link (`/virtualization?platform=<id>`). */
export function buildVirtualizationPlatformHref(platformId: string): string {
  return `/virtualization?platform=${encodeURIComponent(platformId)}`
}

/**
 * Build Widget 2 "View all" link to `/virtualization` preserving the administrator's active
 * tenant filter and the "Include powered-off / suspended VMs" toggle state (A4.5, T80 c3).
 */
export function buildVirtualizationViewAllHref(opts: {
  tenantFilter?: string | null
  includeInactive: boolean
}): string {
  const params = new URLSearchParams()
  const cleanTenant = opts.tenantFilter?.trim()
  if (cleanTenant) {
    params.set('tenant', cleanTenant)
  }
  if (opts.includeInactive) {
    params.set('include_inactive', 'true')
  }
  const qs = params.toString()
  return qs ? `/virtualization?${qs}` : '/virtualization'
}

/**
 * Filter and sort provisioned VM rows for Widget 2 (A4.5, T80 c3):
 * - Running (`powered_on`) VMs only by default (`includeInactive = false`).
 * - Running VMs ordered by `running_seconds` descending (longest first), followed by inactive VMs
 *   when `includeInactive = true`.
 */
export function sortAndFilterProvisionedVms(
  items: readonly DashboardProvisionedVmView[],
  includeInactive: boolean,
): DashboardProvisionedVmView[] {
  const filtered = includeInactive
    ? [...items]
    : items.filter((vm) => vm.power_state === 'powered_on')

  return filtered.sort((a, b) => {
    const aRunningRank = a.power_state === 'powered_on' ? 0 : 1
    const bRunningRank = b.power_state === 'powered_on' ? 0 : 1
    if (aRunningRank !== bRunningRank) {
      return aRunningRank - bRunningRank
    }
    const aSecs = a.running_seconds ?? -1
    const bSecs = b.running_seconds ?? -1
    if (bSecs !== aSecs) {
      return bSecs - aSecs
    }
    const byName = a.name.toLowerCase().localeCompare(b.name.toLowerCase())
    if (byName !== 0) {
      return byName
    }
    return a.moid.localeCompare(b.moid)
  })
}

export interface QuotaGaugeMetric {
  key: 'vcpu' | 'memory_mb' | 'storage_gb' | 'access_grants'
  label: string
  used: number
  activeNow: number
  limit: number | null
  remaining: number | null
  usedFormatted: string
  limitFormatted: string
  percent: number
  tone: 'success' | 'warning' | 'danger' | 'info'
}

export function computePercent(used: number, limit: number | null): number {
  if (limit === null || limit <= 0) return 0
  const raw = (Math.max(0, used) / limit) * 100
  return Math.min(100, Math.max(0, Math.round(raw)))
}

export function gaugeToneForPercent(
  percent: number,
  hasLimit: boolean,
): 'success' | 'warning' | 'danger' | 'info' {
  if (!hasLimit) return 'info'
  if (percent >= 90) return 'danger'
  if (percent >= 75) return 'warning'
  return 'success'
}

function dimVal(
  dims: QuotaDimensionsView | null | undefined,
  key: keyof QuotaDimensionsView,
): number {
  return dims ? dims[key] : 0
}

/** Build accessible progress-gauge metrics for one tenant's capacity & quota row. */
export function buildTenantQuotaGauges(row: TenantCapacityQuotaView): QuotaGaugeMetric[] {
  const specs: Array<{
    key: 'vcpu' | 'memory_mb' | 'storage_gb' | 'access_grants'
    label: string
    fmt: (n: number) => string
  }> = [
    { key: 'vcpu', label: 'vCPU', fmt: (n) => `${formatCount(n)} vCPU` },
    { key: 'memory_mb', label: 'Memory', fmt: formatMemoryMb },
    { key: 'storage_gb', label: 'Storage', fmt: formatStorageGb },
    { key: 'access_grants', label: 'Access Grants', fmt: (n) => formatCount(n) },
  ]

  return specs.map(({ key, label, fmt }) => {
    const used = dimVal(row.used, key)
    const activeNow = dimVal(row.active_now, key)
    const limit = row.limit ? row.limit[key] : null
    const remaining = row.remaining ? row.remaining[key] : null
    const hasLimit = limit !== null && limit > 0
    const percent = computePercent(used, limit)
    return {
      key,
      label,
      used,
      activeNow,
      limit,
      remaining,
      usedFormatted: fmt(used),
      limitFormatted: limit !== null ? fmt(limit) : 'Unlimited',
      percent,
      tone: gaugeToneForPercent(percent, hasLimit),
    }
  })
}
