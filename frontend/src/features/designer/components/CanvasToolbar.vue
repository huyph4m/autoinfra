<script setup lang="ts">
import { authStore } from '../../../shell/auth/store'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

/**
 * Floating canvas toolbar (Figma pattern, UX-AUDIT §8.8): authoring tools that act on the canvas.
 * Every button keeps its existing hook and keyboard shortcut (A2: Tab/N opens the node creator).
 */
const d = useDesigner()
</script>

<template>
  <div class="dsg-canvas-toolbar" role="toolbar" aria-label="Canvas tools" data-testid="canvas-toolbar">
    <button
      type="button"
      class="dsg-tool dsg-tool-primary"
      title="Add node (N or Tab)"
      aria-keyshortcuts="N"
      data-testid="add-node"
      @click="d.toggleCreator()"
    >
      <Icon name="add-node" :size="16" />
      <span>Add node</span>
      <kbd class="cr-kbd" aria-hidden="true">Tab</kbd>
    </button>
    <button
      type="button"
      class="dsg-tool"
      title="Connect two nodes (C)"
      aria-label="Connect nodes"
      aria-keyshortcuts="C"
      data-testid="connect-nodes"
      :disabled="d.topoNodes.length < 2"
      @click="d.openDialog('connect')"
    >
      <Icon name="connect" :size="16" />
    </button>
    <button type="button" class="dsg-tool" title="Add a sticky note" aria-label="Add note" data-testid="add-note" @click="d.addNote()">
      <Icon name="note" :size="16" />
    </button>
    <span class="dsg-tool-sep" aria-hidden="true" />
    <button type="button" class="dsg-tool" title="Templates" aria-label="Templates" data-testid="open-templates" @click="d.openDialog('templates')">
      <Icon name="grid" :size="16" />
    </button>
    <button type="button" class="dsg-tool" title="Open a scenario" aria-label="Open a scenario" data-testid="open-topology" @click="d.openDialog('open')">
      <Icon name="open" :size="16" />
    </button>
    <button
      type="button"
      class="dsg-tool"
      title="Import / export YAML, JSON, or scenario package"
      aria-label="Import or export"
      data-testid="open-import"
      @click="d.openDialog('import')"
    >
      <Icon name="file" :size="16" />
    </button>
    <span class="dsg-tool-sep" aria-hidden="true" />
    <button type="button" class="dsg-tool" title="Fit view (1)" aria-label="Fit view" data-testid="fit-view" @click="d.viewport?.fit()">
      <Icon name="fit" :size="16" />
    </button>
    <button
      type="button"
      class="dsg-tool"
      title="Keyboard shortcuts (?)"
      aria-label="Keyboard shortcuts"
      data-testid="open-shortcuts"
      @click="d.openDialog('shortcuts')"
    >
      <Icon name="keyboard" :size="16" />
    </button>
    <button
      v-if="authStore.state.nonProductionHeaderMode && !authStore.isAuthenticated.value"
      type="button"
      class="dsg-tool"
      title="Identity"
      aria-label="Identity"
      data-testid="identity"
      @click="d.openDialog('identity')"
    >
      <Icon name="user" :size="16" />
    </button>
  </div>
</template>
