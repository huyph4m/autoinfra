<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api } from '../api/client'
import { ImportError } from '../model/documents'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
const text = ref('')
const error = ref<string | null>(null)
const tab = ref<'export' | 'import'>('export')
const format = ref<'yaml' | 'json' | 'package'>('yaml')
const serverPackage = ref('')
const loadingPackage = ref(false)

watch(
  () => format.value,
  async (fmt) => {
    if (fmt === 'package' && d.scenario && !d.dirty) {
      loadingPackage.value = true
      try {
        const exp = await api.exportScenario(d.scenario.id)
        serverPackage.value = exp.package
      } catch (e) {
        d.toast('error', e instanceof Error ? e.message : String(e))
      } finally {
        loadingPackage.value = false
      }
    }
  },
)

const exportedText = computed(() => {
  if (format.value === 'package') {
    return serverPackage.value || d.exportAs('yaml')
  }
  return d.exportAs(format.value)
})

function download() {
  const ext = format.value === 'json' ? 'json' : 'yaml'
  const blob = new Blob([exportedText.value], { type: 'text/plain' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = `${(d.meta.name || 'scenario').toLowerCase().replace(/[^a-z0-9]+/g, '-')}.${ext}`
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 1000)
}

async function copy() {
  try {
    await navigator.clipboard.writeText(exportedText.value)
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

async function doImport() {
  error.value = null
  try {
    await d.importPackageOrTopology(text.value)
  } catch (e) {
    error.value = e instanceof ImportError ? e.message : String(e)
  }
}
</script>

<template>
  <div class="modal-backdrop" @click.self="d.closeDialog()">
    <div
      class="modal wide"
      role="dialog"
      aria-modal="true"
      aria-label="Import and export"
      data-testid="import-export"
    >
      <header>
        <h2>Import / export</h2>
        <button type="button" class="icon-btn" aria-label="Close" @click="d.closeDialog()">
          <Icon name="close" />
        </button>
      </header>
      <div class="tabs">
        <button
          type="button"
          :class="{ on: tab === 'export' }"
          data-testid="tab-export"
          @click="tab = 'export'"
        >
          Export
        </button>
        <button
          type="button"
          :class="{ on: tab === 'import' }"
          data-testid="tab-import"
          @click="tab = 'import'"
        >
          Import
        </button>
      </div>
      <div v-if="tab === 'export'" class="body">
        <div class="bar">
          <label class="inline">
            <input v-model="format" type="radio" value="yaml" /> YAML
          </label>
          <label class="inline">
            <input v-model="format" type="radio" value="json" /> JSON
          </label>
          <label v-if="d.scenario && !d.dirty" class="inline">
            <input v-model="format" type="radio" value="package" data-testid="format-package" />
            Scenario package
          </label>
          <span class="spacer" />
          <button type="button" class="btn small" @click="copy">Copy</button>
          <button
            type="button"
            class="btn small primary"
            :disabled="loadingPackage"
            data-testid="download"
            @click="download"
          >
            Download
          </button>
        </div>
        <textarea
          readonly
          class="code"
          aria-label="Exported document"
          data-testid="export-text"
          :value="exportedText"
        />
        <small class="muted">
          The document includes layout hints; they never change the topology content hash.
        </small>
      </div>
      <div v-else class="body">
        <div class="bar">
          <input
            type="file"
            accept=".yaml,.yml,.json,text/plain"
            aria-label="Import scenario or topology file"
            data-testid="import-file"
            @change="pick"
          />
        </div>
        <textarea
          v-model="text"
          class="code"
          aria-label="Document to import"
          placeholder="Paste a YAML/JSON topology or exported scenario package"
          data-testid="import-text"
        />
        <p v-if="error" class="err" role="alert" data-testid="import-error">{{ error }}</p>
        <div class="bar">
          <small class="muted">
            Topology YAML/JSON replaces the canvas; scenario packages import through the scenario
            service.
          </small>
          <span class="spacer" />
          <button
            type="button"
            class="btn primary"
            :disabled="!text.trim()"
            data-testid="import-apply"
            @click="doImport"
          >
            Import
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
