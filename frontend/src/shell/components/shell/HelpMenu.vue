<script setup lang="ts">
import { ref } from 'vue'
import Icon from '../Icon.vue'
import Popover from '../Popover.vue'

// Help (§6.1): keyboard shortcuts and the core vocabulary, bundled with the app (no external links).
const open = ref(false)
const isMac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform)
const mod = isMac ? '⌘' : 'Ctrl'
</script>

<template>
  <Popover v-model:open="open" label="Help" panel-class="cr-popover-wide" test-id="shell-help-panel">
    <template #trigger="{ toggle, open: isOpen, panelId }">
      <button
        type="button"
        class="cr-topbar-btn"
        aria-label="Help and keyboard shortcuts"
        :aria-expanded="isOpen"
        :aria-controls="isOpen ? panelId : undefined"
        data-testid="shell-help"
        @click="toggle"
      >
        <Icon name="help" :size="20" />
      </button>
    </template>
    <div class="cr-popover-head"><span>Keyboard shortcuts</span></div>
    <dl class="cr-help-keys">
      <dt><kbd class="cr-kbd">{{ mod }}</kbd> <kbd class="cr-kbd">K</kbd></dt>
      <dd>Search or jump to</dd>
      <dt><kbd class="cr-kbd">Esc</kbd></dt>
      <dd>Close the top-most dialog or menu</dd>
      <dt><kbd class="cr-kbd">Tab</kbd> / <kbd class="cr-kbd">N</kbd></dt>
      <dd>Designer: open the node creator</dd>
      <dt><kbd class="cr-kbd">?</kbd></dt>
      <dd>Designer: all canvas shortcuts</dd>
    </dl>
    <div class="cr-popover-sep" />
    <div class="cr-popover-section-label">Words we use</div>
    <dl class="cr-help-keys">
      <dt>Scenario</dt>
      <dd>A versioned topology design.</dd>
      <dt>Range</dt>
      <dd>A provisioned copy of an approved scenario revision.</dd>
      <dt>Run</dt>
      <dd>A test case executed against a range.</dd>
      <dt>Evidence</dt>
      <dd>Hash-verified results: valid, partial, invalid or failed.</dd>
      <dt>Simulated</dt>
      <dd>Objects served by a simulated provider, never real infrastructure.</dd>
    </dl>
  </Popover>
</template>

<style>
.cr-help-keys {
  display: grid;
  grid-template-columns: max-content 1fr;
  gap: 6px 12px;
  margin: 0;
  padding: 4px 10px 10px;
  font-size: var(--cr-fs-sm);
}
.cr-help-keys dt {
  font-weight: 500;
  color: var(--cr-text-primary);
}
.cr-help-keys dd {
  margin: 0;
  color: var(--cr-text-secondary);
}
</style>
