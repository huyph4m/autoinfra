<script setup lang="ts">
import { onBeforeUnmount, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import { authStore } from '../../shell/auth/store'
import Canvas from './components/Canvas.vue'
import IdentityDialog from './components/IdentityDialog.vue'
import ImportExportDialog from './components/ImportExportDialog.vue'
import LinkDetails from './components/LinkDetails.vue'
import NodeCreator from './components/NodeCreator.vue'
import NodeDetails from './components/NodeDetails.vue'
import OpenDialog from './components/OpenDialog.vue'
import ProblemsDrawer from './components/ProblemsDrawer.vue'
import RevisionsDialog from './components/RevisionsDialog.vue'
import ShortcutsDialog from './components/ShortcutsDialog.vue'
import TemplatesGallery from './components/TemplatesGallery.vue'
import Toasts from './components/Toasts.vue'
import TopBar from './components/TopBar.vue'
import { useDesigner } from './state/designer'

const d = useDesigner()
const route = useRoute()
let timer: ReturnType<typeof setInterval> | undefined

function typing(t: EventTarget | null): boolean {
  const el = t as HTMLElement | null
  if (!el) return false
  return el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName)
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
    if (d.dialog) d.closeDialog()
    else if (d.panel) d.closePanel()
    else if (d.problemsOpen) d.problemsOpen = false
    return
  }
  if (typing(e.target)) return
  if (d.dialog) return
  if (e.key === 'Tab' && !mod && !e.altKey) {
    e.preventDefault()
    d.toggleCreator()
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

onMounted(async () => {
  window.addEventListener('keydown', onKey)
  window.addEventListener('beforeunload', onBeforeUnload)
  await d.loadCatalog()
  const paramRev = typeof route.params.revisionId === 'string' ? route.params.revisionId : null
  const m = /^#\/revision\/([\w.-]+)$/.exec(window.location.hash)
  if (paramRev) await d.loadRevision(paramRev)
  else if (m) await d.loadRevision(m[1])
  if (d.needsIdentity && authStore.state.nonProductionHeaderMode && !authStore.isAuthenticated.value) {
    d.openDialog('identity')
  }
  timer = setInterval(() => void d.refreshLive(), 5000)
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey)
  window.removeEventListener('beforeunload', onBeforeUnload)
  clearInterval(timer)
})
watch(
  () => d.revision?.id,
  () => void d.refreshLive(),
)
// Opening the node details by double-click also selects the node (Vue Flow does that on click).
</script>

<template>
  <div class="app">
    <TopBar />
    <div class="workspace">
      <div class="main">
        <Canvas />
        <ProblemsDrawer v-if="d.problemsOpen" />
      </div>
      <NodeCreator v-if="d.panel === 'creator'" />
      <NodeDetails v-else-if="d.panel === 'details'" />
      <LinkDetails v-else-if="d.panel === 'link'" />
    </div>
    <TemplatesGallery v-if="d.dialog === 'templates'" />
    <RevisionsDialog v-if="d.dialog === 'revisions'" />
    <ImportExportDialog v-if="d.dialog === 'import'" />
    <OpenDialog v-if="d.dialog === 'open'" />
    <IdentityDialog v-if="d.dialog === 'identity' && authStore.state.nonProductionHeaderMode && !authStore.isAuthenticated.value" />
    <ShortcutsDialog v-if="d.dialog === 'shortcuts'" />
    <Toasts />
  </div>
</template>
