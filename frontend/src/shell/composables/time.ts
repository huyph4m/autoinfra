/** Shared time formatting (§9.11): clock times, compact ages and countdowns with units. */

export function formatClock(iso: string | null | undefined, withSeconds = false): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  if (!withSeconds) return `${hh}:${mm}`
  return `${hh}:${mm}:${String(d.getSeconds()).padStart(2, '0')}`
}

/** "35 min", "2 h", "1 d" since `iso` (never negative). */
export function formatAge(iso: string | null | undefined, nowMs: number): string {
  if (!iso) return '—'
  const t = Date.parse(iso)
  if (!Number.isFinite(t)) return '—'
  const minutes = Math.max(0, Math.floor((nowMs - t) / 60_000))
  if (minutes < 1) return 'now'
  if (minutes < 60) return `${minutes} min`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} h`
  return `${Math.floor(hours / 24)} d`
}

/** "3 h 18 m" until `iso`; null when already past. */
export function formatCountdown(iso: string | null | undefined, nowMs: number): string | null {
  if (!iso) return null
  const t = Date.parse(iso)
  if (!Number.isFinite(t)) return null
  const minutes = Math.floor((t - nowMs) / 60_000)
  if (minutes < 0) return null
  const h = Math.floor(minutes / 60)
  const m = minutes % 60
  if (h >= 48) return `${Math.floor(h / 24)} d`
  return h > 0 ? `${h} h ${m} m` : `${m} m`
}

/** Middle-truncate a mono identifier (§9.11): `ins_1fc1c9…e37bc`; the full value goes in `title`. */
export function truncateMiddle(value: string | null | undefined, max = 16): string {
  const text = value ?? ''
  if (text.length <= max) return text
  const head = Math.ceil((max - 1) / 2)
  const tail = Math.floor((max - 1) / 2)
  return `${text.slice(0, head)}…${text.slice(text.length - tail)}`
}
