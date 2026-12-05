<script setup lang="ts">
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
const rows: [string, string][] = [
  ['N / Tab (on canvas)', 'Open or close the node definitions palette'],
  ['C', 'Connect two nodes on the canvas'],
  ['Enter / Double-click node', 'Open node details & parameter schema form'],
  ['[ / ]', 'Select previous / next node on the canvas'],
  ['Arrow keys (+ Shift)', 'Move selected node(s) on grid'],
  ['Ctrl/Cmd + S', 'Save scenario draft / layout'],
  ['Ctrl/Cmd + Z / Shift+Z', 'Undo / redo'],
  ['Ctrl/Cmd + C / V / D', 'Copy, paste, duplicate selection'],
  ['Ctrl/Cmd + A', 'Select all nodes'],
  ['Delete / Backspace', 'Delete selected node(s) or link(s)'],
  ['1', 'Fit the canvas view'],
  ['Esc', 'Close active drawer or dialog'],
]
</script>

<template>
  <div class="modal-backdrop" @click.self="d.closeDialog()">
    <div
      class="modal"
      role="dialog"
      aria-modal="true"
      aria-label="Keyboard shortcuts"
      data-testid="shortcuts-dialog"
    >
      <header>
        <h2>Keyboard shortcuts</h2>
        <button type="button" class="icon-btn" aria-label="Close" @click="d.closeDialog()">
          <Icon name="close" />
        </button>
      </header>
      <table class="keys">
        <tbody>
          <tr v-for="[k, v] in rows" :key="k">
            <th scope="row" style="text-align: left; font-weight: 500">
              <kbd>{{ k }}</kbd>
            </th>
            <td>{{ v }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>
