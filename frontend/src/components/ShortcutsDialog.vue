<script setup lang="ts">
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
const rows: [string, string][] = [
  ['Tab', 'Open or close the node creator'],
  ['Double-click a node', 'Node details'],
  ['Click a link label', 'Link details'],
  ['Ctrl/Cmd + S', 'Save draft'],
  ['Ctrl/Cmd + Z / Shift+Z', 'Undo / redo'],
  ['Ctrl/Cmd + C / V / D', 'Copy, paste, duplicate'],
  ['Ctrl/Cmd + A', 'Select all'],
  ['Delete / Backspace', 'Delete the selection'],
  ['Shift + drag', 'Box select'],
  ['Ctrl/Cmd + click', 'Add to selection'],
  ['1', 'Fit the view'],
  ['Esc', 'Close panels and dialogs'],
]
</script>

<template>
  <div class="modal-backdrop" @click.self="d.closeDialog()">
    <div class="modal" role="dialog" aria-label="Keyboard shortcuts">
      <header>
        <h2>Keyboard shortcuts</h2>
        <button class="icon-btn" aria-label="Close" @click="d.closeDialog()"><Icon name="close" /></button>
      </header>
      <table class="keys">
        <tr v-for="[k, v] in rows" :key="k"><td><kbd>{{ k }}</kbd></td><td>{{ v }}</td></tr>
      </table>
    </div>
  </div>
</template>
