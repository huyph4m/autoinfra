import { computed, ref } from 'vue'

export type LocaleCode = 'en' | (string & {})
export type MessageDictionary = Record<string, string>

const EN_MESSAGES: MessageDictionary = {
  'app.brand': 'AutoInfra Cyber Range',
  'app.subtitle': 'Enterprise Range Orchestration Platform',
  'app.skipToMain': 'Skip to main workspace',
  'nav.primaryLabel': 'Primary navigation',
  'nav.collapse': 'Collapse navigation rail',
  'nav.expand': 'Expand navigation rail',
  'nav.group.overview': 'Overview',
  'nav.group.workspace': 'Workspace',
  'nav.group.knowledge': 'Knowledge',
  'nav.group.operations': 'Evaluation & POC',
  'nav.group.admin': 'Administration',
  'nav.overview': 'Overview',
  'topbar.tenant': 'Tenant',
  'topbar.sessionActive': 'Session active',
  'topbar.signOut': 'Sign out',
  'topbar.signingOut': 'Signing out…',
  'auth.signInTitle': 'Sign in to Cyber Range Platform',
  'auth.signInSubtitle': 'Authenticate with your platform account to access your tenant workspace.',
  'auth.loginLabel': 'Username',
  'auth.loginPlaceholder': 'Enter your login name',
  'auth.passwordLabel': 'Password',
  'auth.passwordPlaceholder': 'Enter your password',
  'auth.signInButton': 'Sign in',
  'auth.signingInButton': 'Signing in…',
  'auth.sessionExpiredBanner': 'Your session has expired. Sign in again to return to where you left off.',
  'auth.signedOutBanner': 'You have signed out safely.',
  'auth.missingCredentials': 'Enter both your username and password.',
  'forbidden.title': 'Access restricted',
  'forbidden.description': 'Your account does not hold the permissions required to open this workspace.',
  'forbidden.backHome': 'Return to overview',
  'notFound.title': 'Page not found',
  'notFound.description': 'The requested workspace address does not match any registered route.',
  'notFound.backHome': 'Return to overview',
  'home.welcomeTitle': 'Platform Command Workspace',
  'home.welcomeSubtitle': 'Select a workspace module below or from the left navigation rail.',
  'home.permissionsTitle': 'Active Session Summary',
  'home.noModules': 'No workspace modules are available for your current role assignments.',
  'table.searchPlaceholder': 'Search records…',
  'table.searchLabel': 'Search table',
  'table.emptyTitle': 'No matching records',
  'table.emptyDescription': 'Adjust your search query or filters to find matching items.',
  'table.showing': 'Showing {from}–{to} of {total}',
  'table.zeroShowing': '0 records',
  'table.pageSize': 'Rows per page',
  'table.previousPage': 'Previous',
  'table.nextPage': 'Next',
  'confirm.cancel': 'Cancel',
  'confirm.proceed': 'Confirm',
  'confirm.reasonLabel': 'Reason',
  'confirm.reasonPlaceholder': 'State the operational reason…',
  'confirm.typeToConfirm': 'Type "{expected}" to confirm',
  'error.codeLabel': 'Error code',
  'error.retry': 'Retry',
  'loading.default': 'Loading workspace data…',
}

const catalogs = ref<Record<string, MessageDictionary>>({
  en: { ...EN_MESSAGES },
})

const localeRef = ref<LocaleCode>('en')

export const currentLocale = computed(() => localeRef.value)

export function setLocale(locale: LocaleCode): void {
  localeRef.value = locale
}

export function registerMessages(locale: LocaleCode, messages: MessageDictionary): void {
  catalogs.value = {
    ...catalogs.value,
    [locale]: {
      ...(catalogs.value[locale] ?? {}),
      ...messages,
    },
  }
}

export function t(key: string, vars?: Record<string, string | number>): string {
  const dict = catalogs.value[localeRef.value] ?? catalogs.value.en
  const template = dict?.[key] ?? catalogs.value.en[key] ?? key
  if (!vars) return template
  return template.replace(/\{(\w+)\}/g, (_match, name: string) => {
    const val = vars[name]
    return val === undefined ? `{${name}}` : String(val)
  })
}

export function useI18n() {
  return {
    locale: currentLocale,
    setLocale,
    registerMessages,
    t,
  }
}
