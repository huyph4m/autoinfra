/** Recently visited pages for the command palette (session-scoped; paths and titles only). */
export interface RecentEntry {
  path: string
  title: string
}

const KEY = 'cyberrange.recent'
const MAX = 6
const SKIP = /^\/(sign-in|forbidden|accept-invitation)(\/|$)/

export function readRecent(): RecentEntry[] {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return []
    const parsed = JSON.parse(window.sessionStorage.getItem(KEY) ?? '[]') as unknown
    return Array.isArray(parsed)
      ? (parsed as RecentEntry[]).filter((e) => typeof e?.path === 'string' && typeof e?.title === 'string')
      : []
  } catch {
    return []
  }
}

export function rememberRecent(entry: RecentEntry): void {
  if (SKIP.test(entry.path)) return
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return
    const next = [entry, ...readRecent().filter((e) => e.path !== entry.path)].slice(0, MAX)
    window.sessionStorage.setItem(KEY, JSON.stringify(next))
  } catch {
    /* restricted storage */
  }
}
