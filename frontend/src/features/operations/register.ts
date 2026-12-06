import { authStore } from '../../shell/auth/store'
import { defineFeature } from '../../shell/registry'

const TestCasesView = () => import('./views/TestCasesView.vue')
const RunsListView = () => import('./views/RunsListView.vue')
const RunDetailView = () => import('./views/RunDetailView.vue')
const EvidenceView = () => import('./views/EvidenceView.vue')
const PocView = () => import('./views/PocView.vue')
const PocCharterDetailView = () => import('./views/PocCharterDetailView.vue')

export default defineFeature({
  id: 'operations',
  label: 'Evaluation & POC',
  icon: 'operations',
  navGroup: 'operations',
  order: 10,
  to: '/operations/testcases',
  requiredPermissions: [
    'testcase.view',
    'run.view',
    'run.approve',
    'evidence.view',
    'poc.charter_view',
    'poc.session_attest',
  ],
  permissionMode: 'any',
  navItems: [
    {
      id: 'operations-testcases',
      label: 'Test Cases',
      to: '/operations/testcases',
      icon: 'testcases',
      navGroup: 'operations',
      order: 10,
      requiredPermissions: ['testcase.view'],
    },
    {
      id: 'operations-runs',
      label: 'Evaluation Runs',
      to: '/operations/runs',
      icon: 'runs',
      navGroup: 'operations',
      order: 20,
      requiredPermissions: ['run.view', 'run.approve'],
      permissionMode: 'any',
    },
    {
      id: 'operations-evidence',
      label: 'Evidence & Scorecards',
      to: '/operations/evidence',
      icon: 'evidence',
      navGroup: 'operations',
      order: 30,
      requiredPermissions: ['evidence.view'],
    },
    {
      id: 'operations-poc',
      label: 'POC & Bake-offs',
      to: '/operations/poc',
      icon: 'poc',
      navGroup: 'operations',
      order: 40,
      requiredPermissions: ['poc.charter_view', 'poc.session_attest'],
      permissionMode: 'any',
    },
  ],
  routes: [
    {
      path: '/operations',
      name: 'operations-root',
      redirect: () => {
        if (authStore.hasPermission('testcase.view')) return '/operations/testcases'
        if (authStore.hasPermissions(['run.view', 'run.approve'], 'any')) return '/operations/runs'
        if (authStore.hasPermission('evidence.view')) return '/operations/evidence'
        if (authStore.hasPermissions(['poc.charter_view', 'poc.session_attest'], 'any')) {
          return '/operations/poc'
        }
        return '/forbidden?from=/operations'
      },
      meta: {
        title: 'Evaluation & POC Operations',
        requiredPermissions: [
          'testcase.view',
          'run.view',
          'run.approve',
          'evidence.view',
          'poc.charter_view',
          'poc.session_attest',
        ],
        permissionMode: 'any',
      },
    },
    {
      path: '/operations/testcases',
      name: 'operations-testcases',
      component: TestCasesView,
      meta: {
        title: 'Test Cases & Stimulus Resolver',
        requiredPermissions: ['testcase.view'],
      },
    },
    {
      path: '/operations/runs',
      name: 'operations-runs',
      component: RunsListView,
      meta: {
        title: 'Evaluation Runs',
        requiredPermissions: ['run.view', 'run.approve'],
        permissionMode: 'any',
      },
    },
    {
      path: '/operations/runs/:id',
      name: 'operations-run-detail',
      component: RunDetailView,
      meta: {
        title: 'Evaluation Run Console',
        requiredPermissions: ['run.view', 'run.approve'],
        permissionMode: 'any',
      },
    },
    {
      path: '/operations/evidence',
      name: 'operations-evidence',
      component: EvidenceView,
      meta: {
        title: 'Evidence Packages & Scorecards',
        requiredPermissions: ['evidence.view'],
      },
    },
    {
      path: '/operations/evidence/:runId',
      name: 'operations-evidence-detail',
      component: EvidenceView,
      meta: {
        title: 'Evidence & Scorecard Inspector',
        requiredPermissions: ['evidence.view'],
      },
    },
    {
      path: '/operations/poc',
      name: 'operations-poc',
      component: PocView,
      meta: {
        title: 'POC Charters & Bake-offs',
        requiredPermissions: ['poc.charter_view', 'poc.session_attest'],
        permissionMode: 'any',
      },
    },
    {
      path: '/operations/poc/charters/:id',
      name: 'operations-poc-charter',
      component: PocCharterDetailView,
      meta: {
        title: 'POC Charter & Session Workspace',
        requiredPermissions: ['poc.charter_view', 'poc.session_attest'],
        permissionMode: 'any',
      },
    },
  ],
})
