<script setup lang="ts">
import { ref } from 'vue'
import { ImportError } from '../model/documents'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
const text = ref('')
const error = ref<string | null>(null)
const tab = ref<'export' | 'import'>('export')
const format = ref<'yaml' | 'json'>('yaml')

function exported() {
  return d.exportAs(format.value)
}
function download() {
  const blob = new Blob([exported()], { type: 'text/plain' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = `${(d.meta.name || 'topology').toLowerCase().replace(/[^a-z0-9]+/g, '-')}.${format.value}`
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 1000)
}
async function copy() {
  try {
    await navigator.clipboard.writeText(exported())
    d.toast('success', 'Copied to the clipboard.')
  } catch {
    d.toast('error', 'The browser refused clipboard access; select the text and copy it.')
  }
}
function pick(e: Event) {
  const file = (e.target as HTMLInputElement).files?.[0]
  if (!file) return
  void file.text().then((t) => (text.value = t))
}
function doImport() {
  error.value = null
  try {
    d.importText(text.value)
  } catch (e) {
    error.value = e instanceof ImportError ? e.message : String(e)
  }
}
</script>

<template>
  <div class="modal-backdrop" @click.self="d.closeDialog()">
    <div class="modal wide" role="dialog" aria-label="Import and export" data-testid="import-export">
      <header>
        <h2>Import / export</h2>
        <button class="icon-btn" aria-label="Close" @click="d.closeDialog()"><Icon name="close" /></button>
      </header>
      <div class="tabs">
        <button :class="{ on: tab === 'export' }" data-testid="tab-export" @click="tab = 'export'">Export</button>
        <button :class="{ on: tab === 'import' }" data-testid="tab-import" @click="tab = 'import'">Import</button>
      </div>
      <div v-if="tab === 'export'" class="body">
        <div class="bar">
          <label class="inline"><input v-model="format" type="radio" value="yaml" /> YAML</label>
          <label class="inline"><input v-model="format" type="radio" value="json" /> JSON</label>
          <span class="spacer" />
          <button class="btn small" @click="copy">Copy</button>
          <button class="btn small primary" data-testid="download" @click="download">Download</button>
        </div>
        <textarea readonly class="code" data-testid="export-text" :value="exported()" />
        <small class="muted">The document includes layout hints; they never change the content hash.</small>
      </div>
      <div v-else class="body">
        <div class="bar"><input type="file" accept=".yaml,.yml,.json,text/plain" data-testid="import-file" @change="pick" /></div>
        <textarea v-model="text" class="code" placeholder="Paste a YAML or JSON topology document" data-testid="import-text" />
        <p v-if="error" class="err" data-testid="import-error">{{ error }}</p>
        <div class="bar">
          <small class="muted">The document replaces the canvas. It is checked by the server when you validate or save.</small>
          <span class="spacer" />
          <button class="btn primary" :disabled="!text.trim()" data-testid="import-apply" @click="doImport">Import</button>
        </div>
      </div>
    </div>
  </div>
</template>
