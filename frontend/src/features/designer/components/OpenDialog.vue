<script setup lang="ts">
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()

async function open(scenarioId: string) {
  d.closeDialog()
  await d.loadScenario(scenarioId)
}

function startNewBlank() {
  d.closeDialog()
  d.newScenario(true)
}
</script>

<template>
  <div class="modal-backdrop" @click.self="d.closeDialog()">
    <div class="modal" role="dialog" aria-modal="true" aria-label="Open scenario" data-testid="open-dialog">
      <header>
        <h2>Open a scenario</h2>
        <button type="button" class="icon-btn" aria-label="Close" @click="d.closeDialog()">
          <Icon name="close" />
        </button>
      </header>
      <div style="padding: 10px 16px; border-bottom: 1px solid var(--cr-border)">
        <button
          type="button"
          class="btn small"
          data-testid="open-new-blank"
          @click="startNewBlank"
        >
          + New blank scenario
        </button>
      </div>
      <p v-if="d.scenarios.length === 0" class="muted pad">No scenarios yet.</p>
      <button
        v-for="s in d.scenarios"
        :key="s.id"
        type="button"
        class="open-row"
        :data-testid="`open-${s.id}`"
        @click="open(s.id)"
      >
        <strong>{{ s.title }}</strong>
        <span class="muted">
          {{ s.id }} · v{{ s.version }} · {{ s.status.replace(/_/g, ' ') }}
        </span>
      </button>
    </div>
  </div>
</template>
