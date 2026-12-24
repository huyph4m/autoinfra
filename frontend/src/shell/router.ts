import type { InjectionKey } from 'vue'
import {
  type Router,
  type RouterHistory,
  type RouteRecordRaw,
  createRouter,
  createWebHistory,
} from 'vue-router'
import { type AuthStore, authStore, sanitizeRedirectPath } from './auth/store'
import { type FeatureModule, discoverFeatures } from './registry'
import ForbiddenView from './views/ForbiddenView.vue'
import NotFoundView from './views/NotFoundView.vue'
import ShellHomeView from './views/ShellHomeView.vue'
import SignInView from './views/SignInView.vue'

export const SHELL_FEATURES_KEY: InjectionKey<readonly FeatureModule[]> = Symbol('ShellFeatures')

export interface CreateShellRouterOptions {
  features?: readonly FeatureModule[]
  auth?: AuthStore
  history?: RouterHistory
}

export function buildShellRoutes(
  features: readonly FeatureModule[],
  auth: AuthStore,
): RouteRecordRaw[] {
  const featureRoutes: RouteRecordRaw[] = features.flatMap((f) => f.routes)
  const hasExplicitRoot = featureRoutes.some((r) => r.path === '/')
  const dashboardRoute = featureRoutes.find((r) => r.path === '/dashboard')

  const builtInRoutes: RouteRecordRaw[] = [
    {
      path: '/sign-in',
      name: 'shell-sign-in',
      component: SignInView,
      meta: {
        public: true,
        title: 'Sign in',
      },
    },
    {
      path: '/forbidden',
      name: 'shell-forbidden',
      component: ForbiddenView,
      meta: {
        title: 'Access restricted',
      },
    },
  ]

  if (!hasExplicitRoot) {
    if (dashboardRoute) {
      builtInRoutes.push({
        path: '/welcome',
        name: 'shell-welcome',
        component: ShellHomeView,
        meta: { title: 'Overview' },
      })
      // Landing is resolved in `beforeEnter`, which runs after the global guard has awaited
      // `auth.initialize()`, so permissions are known (UX-030).
      builtInRoutes.push({
        path: '/',
        name: 'shell-root',
        component: ShellHomeView,
        meta: { title: 'Home' },
        beforeEnter: () => {
          const reqPerms = dashboardRoute.meta?.requiredPermissions
          const mode = dashboardRoute.meta?.permissionMode ?? 'all'
          if (auth.hasPermissions(reqPerms, mode)) {
            return '/dashboard'
          }
          return '/welcome'
        },
      })
    } else {
      builtInRoutes.push({
        path: '/',
        name: 'shell-home',
        component: ShellHomeView,
        meta: {
          title: 'Overview',
        },
      })
    }
  }

  return [
    ...builtInRoutes,
    ...featureRoutes,
    {
      path: '/:pathMatch(.*)*',
      name: 'shell-not-found',
      component: NotFoundView,
      meta: {
        title: 'Page not found',
      },
    },
  ]
}

export function createShellRouter(options: CreateShellRouterOptions = {}): {
  router: Router
  features: readonly FeatureModule[]
  dispose: () => void
} {
  const features = options.features ?? discoverFeatures()
  const auth = options.auth ?? authStore
  const history = options.history ?? createWebHistory()

  const router = createRouter({
    history,
    routes: buildShellRoutes(features, auth),
  })

  router.beforeEach(async (to) => {
    await auth.initialize()

    // Non-production test-header server compatibility for legacy `/designer` e2e suite (T17 -> T54).
    if (
      auth.state.nonProductionHeaderMode &&
      !auth.isAuthenticated.value &&
      to.path.startsWith('/designer')
    ) {
      return true
    }

    if (to.meta.public) {
      if (to.path === '/sign-in' && auth.isAuthenticated.value) {
        return auth.consumeRedirect(to.query.redirect)
      }
      return true
    }

    if (!auth.isAuthenticated.value) {
      const target = sanitizeRedirectPath(to.fullPath)
      return {
        path: '/sign-in',
        query: target !== '/' ? { redirect: target } : undefined,
      }
    }

    for (const record of to.matched) {
      const perms = record.meta.requiredPermissions
      if (perms && perms.length > 0) {
        const mode = record.meta.permissionMode ?? 'all'
        if (!auth.hasPermissions(perms, mode)) {
          return {
            name: 'shell-forbidden',
            query: {
              from: to.path,
              required: perms.join(','),
            },
            replace: true,
          }
        }
      }
    }

    return true
  })

  // `document.title` for every route (§6.4); the shell refines it with object names.
  router.afterEach((to) => {
    if (typeof document === 'undefined') return
    const title = typeof to.meta?.title === 'string' && to.meta.title ? to.meta.title : null
    document.title = title ? `${title} — AutoInfra` : 'AutoInfra'
  })

  const unsubscribeExpiry = auth.onSessionExpired((returnPath) => {
    const current = router.currentRoute.value
    const effectiveReturn =
      current.path !== '/sign-in' ? sanitizeRedirectPath(current.fullPath) : returnPath
    auth.setPendingRedirect(effectiveReturn)
    if (current.path !== '/sign-in') {
      void router.replace({
        path: '/sign-in',
        query: {
          ...(effectiveReturn !== '/' ? { redirect: effectiveReturn } : {}),
          expired: '1',
        },
      })
    }
  })

  return {
    router,
    features,
    dispose: unsubscribeExpiry,
  }
}
