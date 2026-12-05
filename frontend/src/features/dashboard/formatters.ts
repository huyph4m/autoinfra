import type { QuotaDimensionsView, TenantCapacityQuotaView } from './types'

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
