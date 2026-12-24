import { computed, readonly, ref } from 'vue'

/** Resolved theme applied to `html[data-theme]`. */
export type ShellTheme = 'light' | 'dark'
/** User preference; `system` follows `prefers-color-scheme` (§9.0, §10.8 Q8). */
export type ThemePreference = ShellTheme | 'system'
/** Direction C ships balanced density by default with a per-user compact option (§9.0, Q10). */
export type ShellDensity = 'balanced' | 'compact'

const THEME_STORAGE_KEY = 'cyberrange.theme'
const DENSITY_STORAGE_KEY = 'cyberrange.density'

function readStorage(key: string): string | null {
  try {
    if (typeof window !== 'undefined' && window.localStorage) return window.localStorage.getItem(key)
  } catch {
    /* restricted storage */
  }
  return null
}

function writeStorage(key: string, value: string): void {
  try {
    if (typeof window !== 'undefined' && window.localStorage) window.localStorage.setItem(key, value)
  } catch {
    /* restricted storage */
  }
}

function systemPrefersDark(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false
  return window.matchMedia('(prefers-color-scheme: dark)').matches
}

function readInitialPreference(): ThemePreference {
  const saved = readStorage(THEME_STORAGE_KEY)
  if (saved === 'dark' || saved === 'light' || saved === 'system') return saved
  return 'system'
}

function readInitialDensity(): ShellDensity {
  return readStorage(DENSITY_STORAGE_KEY) === 'compact' ? 'compact' : 'balanced'
}

export function resolveTheme(preference: ThemePreference, prefersDark: boolean): ShellTheme {
  if (preference === 'system') return prefersDark ? 'dark' : 'light'
  return preference
}

const preferenceRef = ref<ThemePreference>(readInitialPreference())
const systemDarkRef = ref<boolean>(systemPrefersDark())
const densityRef = ref<ShellDensity>(readInitialDensity())
const themeRef = computed<ShellTheme>(() => resolveTheme(preferenceRef.value, systemDarkRef.value))

function syncDocument(): void {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  // Swap themes atomically: no colour transitions while tokens change (keeps contrast exact).
  root.classList.add('cr-theme-switching')
  root.setAttribute('data-theme', themeRef.value)
  root.setAttribute('data-theme-preference', preferenceRef.value)
  root.setAttribute('data-density', densityRef.value)
  root.style.colorScheme = themeRef.value
  void root.offsetWidth
  const release = () => root.classList.remove('cr-theme-switching')
  if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
    window.requestAnimationFrame(() => window.requestAnimationFrame(release))
  } else {
    release()
  }
}

let mediaListenerBound = false
function bindSystemListener(): void {
  if (mediaListenerBound || typeof window === 'undefined' || typeof window.matchMedia !== 'function') return
  mediaListenerBound = true
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', (event) => {
    systemDarkRef.value = event.matches
    syncDocument()
  })
}

/** Apply a theme preference (`light`, `dark` or `system`) and persist it. */
export function applyTheme(preference: ThemePreference): void {
  preferenceRef.value = preference
  bindSystemListener()
  syncDocument()
  writeStorage(THEME_STORAGE_KEY, preference)
}

/** Flip between explicit light and dark, starting from the theme currently shown. */
export function toggleTheme(): void {
  applyTheme(themeRef.value === 'light' ? 'dark' : 'light')
}

export function applyDensity(density: ShellDensity): void {
  densityRef.value = density
  syncDocument()
  writeStorage(DENSITY_STORAGE_KEY, density)
}

export function useTheme() {
  return {
    theme: themeRef,
    preference: readonly(preferenceRef),
    density: readonly(densityRef),
    setTheme: applyTheme,
    setDensity: applyDensity,
    toggleTheme,
  }
}
