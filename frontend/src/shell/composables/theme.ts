import { readonly, ref } from 'vue'

export type ShellTheme = 'light' | 'dark'

const THEME_STORAGE_KEY = 'cyberrange.theme'

function readInitialTheme(): ShellTheme {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      const saved = window.localStorage.getItem(THEME_STORAGE_KEY)
      if (saved === 'dark' || saved === 'light') return saved
    }
  } catch {
    /* ignore restricted storage */
  }
  return 'light'
}

const themeRef = ref<ShellTheme>(readInitialTheme())

export function applyTheme(theme: ShellTheme): void {
  themeRef.value = theme
  if (typeof document !== 'undefined') {
    document.documentElement.setAttribute('data-theme', theme)
  }
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(THEME_STORAGE_KEY, theme)
    }
  } catch {
    /* ignore */
  }
}

export function toggleTheme(): void {
  applyTheme(themeRef.value === 'light' ? 'dark' : 'light')
}

export function useTheme() {
  return {
    theme: readonly(themeRef),
    setTheme: applyTheme,
    toggleTheme,
  }
}
