<script setup lang="ts">
import './designer.css'
import './designer-c.css'
import { computed, onBeforeUnmount, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { authStore } from '../../shell/auth/store'
import Canvas from './components/Canvas.vue'
import CanvasToolbar from './components/CanvasToolbar.vue'
import ConnectDialog from './components/ConnectDialog.vue'
import ExecutionsDrawer from './components/ExecutionsDrawer.vue'
import IdentityDialog from './components/IdentityDialog.vue'
import ImportExportDialog from './components/ImportExportDialog.vue'
import InstanceExecutionBar from './components/InstanceExecutionBar.vue'
import LaunchDialog from './components/LaunchDialog.vue'
import LinkDetails from './components/LinkDetails.vue'
import NodeCreator from './components/NodeCreator.vue'
import NodeDetails from './components/NodeDetails.vue'
import OpenDialog from './components/OpenDialog.vue'
import OutlinePanel from './components/OutlinePanel.vue'
import ProblemsDrawer from './components/ProblemsDrawer.vue'
import RevisionsDialog from './components/RevisionsDialog.vue'
import ShortcutsDialog from './components/ShortcutsDialog.vue'
import TemplatesGallery from './components/TemplatesGallery.vue'
import Toasts from './components/Toasts.vue'
import TopBar from './components/TopBar.vue'
import { setDesignerRouteSync, useDesigner } from './state/designer'
import { designerMode, modeChosen, outlineOpen, setDesignerMode, syncOutlineForContent } from './state/mode'
import { usePageObject } from '../../shell/navigation/breadcrumbs'

const d = useDesigner()
const route = useRoute()
const router = useRouter()
let timer: ReturnType<typeof setInterval> | undefined

function isTypingControl(t: EventTarget | null): boolean {
  const el = t as HTMLElement | null
  if (!el) return false
  return el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName)
}

function isCanvasPaneFocus(t: EventTarget | null): boolean {
  const el = t as HTMLElement | null
  if (!el || el === document.body || el === document.documentElement) return true
  if (['BUTTON', 'A', 'INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName)) return false
  if (el.closest('.node-card, .side-panel, .topbar, .instance-exec-bar, .problems, .modal-backdrop, .cr-modal-backdrop, .cr-drawer-backdrop, .cr-rail, .cr-topbar')) {
    return false
  }
  return Boolean(el.closest('[data-testid="canvas"]')) || el.id === 'main-workspace'
}

function isActionableElement(t: EventTarget | null): boolean {
  const el = t as HTMLElement | null
  if (!el) return false
  return Boolean(el.closest('button, a, input, textarea, select, [role="button"]'))
}

function onKey(e: KeyboardEvent) {
  const mod = e.ctrlKey || e.metaKey
  const k = e.key.toLowerCase()

  if (k === 's' && mod) {
    e.preventDefault()
    void d.save()
    return
  }

  if (e.key === 'Escape') {
    if (d.pendingConfirm) d.cancelLifecycleConfirm()
    else if (d.executionsOpen) void d.toggleExecutions(false)
    else if (d.dialog) d.closeDialog()
    else if (d.panel) d.closePanel()
    else if (d.problemsOpen) d.problemsOpen = false
    return
  }

  if (isTypingControl(e.target)) return
  if (d.dialog || d.pendingConfirm || d.executionsOpen) return

  // Preserve A2 `Tab` shortcut when focus is on the empty canvas pane, while keeping normal
  // WCAG Tab focus navigation across all interactive buttons, nodes, ports, and drawers!
  if (e.key === 'Tab' && !mod && !e.altKey && !e.shiftKey && isCanvasPaneFocus(e.target)) {
    e.preventDefault()
    d.toggleCreator()
    return
  }

  if (k === 'n' && !mod && !e.altKey) {
    e.preventDefault()
    d.toggleCreator()
  } else if (k === 'c' && !mod && !e.altKey) {
    if (d.topoNodes.length >= 2) {
      e.preventDefault()
      d.openDialog('connect')
    }
  } else if (e.key === 'Enter' && !mod && !isActionableElement(e.target)) {
    if (d.openSelectedDetails()) {
      e.preventDefault()
    }
  } else if (e.key === '[' && !mod) {
    e.preventDefault()
    d.cycleSelection(-1)
  } else if (e.key === ']' && !mod) {
    e.preventDefault()
    d.cycleSelection(1)
  } else if (
    !mod &&
    ['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(e.key) &&
    d.selectedIds.length > 0 &&
    !isActionableElement(e.target)
  ) {
    e.preventDefault()
    const step = e.shiftKey ? 60 : 20
    const dx = e.key === 'ArrowLeft' ? -step : e.key === 'ArrowRight' ? step : 0
    const dy = e.key === 'ArrowUp' ? -step : e.key === 'ArrowDown' ? step : 0
    d.nudgeSelection(dx, dy)
  } else if (mod && k === 'z') {
    e.preventDefault()
    if (e.shiftKey) d.redo()
    else d.undo()
  } else if (mod && k === 'y') {
    e.preventDefault()
    d.redo()
  } else if (mod && k === 'c') {
    d.copySelection()
  } else if (mod && k === 'v') {
    e.preventDefault()
    d.paste()
  } else if (mod && k === 'd') {
    e.preventDefault()
    d.duplicateSelection()
  } else if (mod && k === 'a') {
    e.preventDefault()
    d.selectAll()
  } else if (e.key === 'Delete' || e.key === 'Backspace') {
    e.preventDefault()
    d.removeSelection()
  } else if (k === '1' && !mod) {
    d.viewport?.fit()
  } else if (k === '?') {
    d.openDialog('shortcuts')
  }
}

function onBeforeUnload(e: BeforeUnloadEvent) {
  if (d.dirty) {
    e.preventDefault()
    e.returnValue = ''
  }
}

async function applyRouteTarget() {
  const paramScn =
    typeof route.params.scenarioId === 'string'
      ? route.params.scenarioId
      : typeof route.query.scenario === 'string'
        ? route.query.scenario
        : null
  const paramRev =
    typeof route.params.revisionId === 'string'
      ? route.params.revisionId
      : typeof route.query.revision === 'string'
        ? route.query.revision
        : null
  const hashMatch = /^#\/revision\/([\w.-]+)$/.exec(window.location.hash)

  if (paramScn) {
    if (d.scenario?.id !== paramScn) {
      await d.loadScenario(paramScn)
    }
  } else if (paramRev) {
    await d.loadRevision(paramRev)
  } else if (hashMatch) {
    await d.loadRevision(hashMatch[1])
  } else if (d.scenario && route.path === '/designer') {
    d.newScenario(false)
  }
}

onMounted(async () => {
  setDesignerRouteSync((scenarioId) => {
    const target = scenarioId ? `/designer/${encodeURIComponent(scenarioId)}` : '/designer'
    if (route.path !== target) {
      void router.replace(target)
    }
  })
  window.addEventListener('keydown', onKey)
  window.addEventListener('beforeunload', onBeforeUnload)
  await d.loadCatalog()
  await applyRouteTarget()
  if (
    d.needsIdentity &&
    authStore.state.nonProductionHeaderMode &&
    !authStore.isAuthenticated.value
  ) {
    d.openDialog('identity')
  }
  timer = setInterval(() => void d.refreshLive(), 5000)
})

onBeforeUnmount(() => {
  setDesignerRouteSync(null)
  d.stopInstanceStream()
  window.removeEventListener('keydown', onKey)
  window.removeEventListener('beforeunload', onBeforeUnload)
  clearInterval(timer)
})

watch(
  () => [route.params.scenarioId, route.params.revisionId] as const,
  () => {
    void applyRouteTarget()
  },
)

watch(
  () => authStore.state.activeTenant,
  async (nextTenant, prevTenant) => {
    if (prevTenant && nextTenant && nextTenant !== prevTenant) {
      d.newScenario(true)
      await d.loadCatalog()
    }
  },
)

watch(
  () => d.scenario?.id,
  () => {
    modeChosen.value = false
    void d.refreshLive()
  },
)

watch(
  () => [d.scenario?.id ?? null, d.legacyRevision?.id ?? null] as const,
  () => syncOutlineForContent(d.topoNodes.length > 0),
  { immediate: true },
)

// Live mode follows the launched range unless the user picked a mode (UX-013, A3 item 4).
watch(
  () => d.activeInstance?.id ?? null,
  (id) => {
    if (id && !modeChosen.value) setDesignerMode('live', false)
    if (!id) setDesignerMode('edit', false)
  },
  { immediate: true },
)

if (route.query.mode === 'live') setDesignerMode('live')

const showExecutionBar = computed(
  () => designerMode.value === 'live' || (!d.activeInstance && Boolean(d.runtimeError)),
)

usePageObject(() => ({
  trail: [
    { label: 'Scenarios', to: '/scenarios' },
    ...(d.scenario ? [{ label: d.meta.name || d.scenario.title, to: `/scenarios/${d.scenario.id}` }] : []),
  ],
  title: 'Designer',
  tab: designerMode.value === 'live' ? 'Live' : undefined,
}))
</script>

<template>
  <div class="app designer-root" :class="`is-${designerMode}`" data-testid="designer-root">
    <TopBar />
    <InstanceExecutionBar v-if="showExecutionBar" />

    <!-- Optimistic Concurrency Version Conflict Banner (T47 / T54 Criterion 2) -->
    <div
      v-if="d.conflict"
      class="conflict-banner"
      role="alert"
      data-testid="version-conflict-banner"
    >
      <div>
        <strong>Save conflict</strong>
        <code data-testid="conflict-code">{{ d.conflict.code }}</code> —
        <span>{{ d.conflict.message }}</span>
        <span v-if="d.conflict.currentVersion !== null" data-testid="conflict-current-version">
          (Current server version: <strong>v{{ d.conflict.currentVersion }}</strong>, your base:
          <strong>v{{ d.conflict.expectedVersion }}</strong>)
        </span>
      </div>
      <div class="conflict-actions">
        <button
          type="button"
          class="btn small primary"
          data-testid="conflict-reload"
          @click="d.reloadAfterConflict()"
        >
          Reload latest
        </button>
        <button
          type="button"
          class="btn small"
          data-testid="conflict-dismiss"
          @click="d.dismissConflict()"
        >
          Dismiss
        </button>
      </div>
    </div>

    <div class="workspace">
      <OutlinePanel v-if="outlineOpen" />
      <div class="main">
        <div class="dsg-canvas-area">
          <Canvas />
          <CanvasToolbar />
        </div>
        <ProblemsDrawer v-if="d.problemsOpen" />
      </div>
      <NodeCreator v-if="d.panel === 'creator'" />
      <NodeDetails v-else-if="d.panel === 'details'" />
      <LinkDetails v-else-if="d.panel === 'link'" />
    </div>

    <ConnectDialog />
    <LaunchDialog />
    <ExecutionsDrawer />
    <TemplatesGallery v-if="d.dialog === 'templates'" />
    <RevisionsDialog v-if="d.dialog === 'revisions'" />
    <ImportExportDialog v-if="d.dialog === 'import'" />
    <OpenDialog v-if="d.dialog === 'open'" />
    <IdentityDialog
      v-if="
        d.dialog === 'identity' &&
        authStore.state.nonProductionHeaderMode &&
        !authStore.isAuthenticated.value
      "
    />
    <ShortcutsDialog v-if="d.dialog === 'shortcuts'" />
    <Toasts />
  </div>
</template>
