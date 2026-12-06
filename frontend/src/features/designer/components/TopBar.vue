<script setup lang="ts">
import { computed } from 'vue'
import { authStore } from '../../../shell/auth/store'
import { counts } from '../model/diagnostics'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()

const tag = computed(() => {
  const scn = d.scenario
  if (scn) {
    if (scn.status === 'approved') {
      return {
        text: `Approved r${scn.approved_number ?? 1}`,
        cls: 'st-approved',
        title: `${scn.id} · v${scn.version} (${scn.latest_approved_revision_id ?? ''})`,
      }
    }
    if (scn.status === 'in_review') {
      return {
        text: 'In review',
        cls: 'st-in_review',
        title: `${scn.id} · v${scn.version} (${scn.draft_revision_id ?? ''})`,
      }
    }
    if (scn.status === 'archived') {
      return {
        text: 'Archived',
        cls: 'st-rejected',
        title: `${scn.id} · v${scn.version}`,
      }
    }
    return {
      text: 'Draft',
      cls: 'st-draft',
      title: `${scn.id} · v${scn.version} (${scn.draft_revision_id ?? ''})`,
    }
  }
  const rev = d.legacyRevision
  if (rev) {
    if (rev.status === 'approved') {
      return { text: `Approved r${rev.number}`, cls: 'st-approved', title: rev.id }
    }
    if (rev.status === 'rejected') {
      return { text: 'Rejected', cls: 'st-rejected', title: rev.id }
    }
    return { text: 'Draft', cls: 'st-draft', title: rev.id }
  }
  return { text: 'Not saved', cls: 'st-new', title: 'No scenario saved yet' }
})

const c = computed(() => counts(d.diagnostics))

function rename(e: Event) {
  const v = (e.target as HTMLInputElement).value.trim()
  if (v && v !== d.meta.name) d.setName(v)
  else (e.target as HTMLInputElement).value = d.meta.name
}
</script>

<template>
  <header class="topbar" data-testid="topbar">
    <div class="brand" title="Scenario Designer" aria-hidden="true">
      <Icon name="grid" :size="20" />
    </div>
    <input
      class="name"
      :value="d.meta.name"
      aria-label="Scenario name"
      data-testid="topology-name"
      @change="rename"
    />
    <span
      class="status"
      :class="tag.cls"
      data-testid="revision-tag"
      :data-scenario-id="d.scenario?.id ?? undefined"
      :data-version="d.scenario?.version ?? undefined"
      :title="tag.title"
    >
      {{ tag.text }}
    </span>
    <span
      v-if="d.scenario"
      class="status"
      data-testid="scenario-version-pill"
      :title="`Scenario ${d.scenario.id} · content v${d.scenario.version} · layout v${d.scenario.layout_version}`"
    >
      v{{ d.scenario.version }}
    </span>
    <span v-if="d.dirty" class="dirty" title="Unsaved changes" data-testid="dirty">
      ● unsaved
    </span>
    <span
      v-if="d.rangeState"
      class="status st-live"
      data-testid="range-state"
      title="State of the instance provisioned from this scenario"
    >
      instance: {{ d.rangeState }}
    </span>
    <span class="spacer" />
    <div class="group">
      <button
        type="button"
        class="btn"
        title="Add node (N or Tab)"
        data-testid="add-node"
        @click="d.toggleCreator()"
      >
        <Icon name="plus" :size="16" /> Add node
      </button>
      <button
        type="button"
        class="btn"
        title="Connect two nodes (C)"
        aria-label="Connect nodes"
        data-testid="connect-nodes"
        :disabled="d.topoNodes.length < 2"
        @click="d.openDialog('connect')"
      >
        <Icon name="network" :size="16" /> <span class="lbl">Connect</span>
      </button>
      <button
        type="button"
        class="btn"
        title="Add a sticky note"
        aria-label="Add note"
        data-testid="add-note"
        @click="d.addNote()"
      >
        <Icon name="note" :size="16" /> <span class="lbl">Note</span>
      </button>
      <button
        type="button"
        class="btn"
        title="Templates"
        aria-label="Templates"
        data-testid="open-templates"
        @click="d.openDialog('templates')"
      >
        <Icon name="grid" :size="16" /> <span class="lbl">Templates</span>
      </button>
      <button
        type="button"
        class="btn"
        title="Open a scenario"
        aria-label="Open a scenario"
        data-testid="open-topology"
        @click="d.openDialog('open')"
      >
        <Icon name="open" :size="16" /> <span class="lbl">Open</span>
      </button>
      <button
        type="button"
        class="btn"
        title="Revisions and diff"
        aria-label="Revisions"
        data-testid="open-revisions"
        @click="d.openDialog('revisions')"
      >
        <Icon name="history" :size="16" /> <span class="lbl">Revisions</span>
      </button>
      <button
        type="button"
        class="btn"
        title="Import / export YAML, JSON, or scenario package"
        aria-label="Import or export"
        data-testid="open-import"
        @click="d.openDialog('import')"
      >
        <Icon name="file" :size="16" /> <span class="lbl">Import / export</span>
      </button>
    </div>
    <div class="group">
      <button
        type="button"
        class="icon-btn"
        title="Undo (Ctrl+Z)"
        aria-label="Undo"
        data-testid="undo"
        :disabled="!d.canUndo"
        @click="d.undo()"
      >
        <Icon name="undo" />
      </button>
      <button
        type="button"
        class="icon-btn"
        title="Redo (Ctrl+Shift+Z)"
        aria-label="Redo"
        data-testid="redo"
        :disabled="!d.canRedo"
        @click="d.redo()"
      >
        <Icon name="redo" />
      </button>
      <button
        type="button"
        class="icon-btn"
        title="Fit view (1)"
        aria-label="Fit view"
        data-testid="fit-view"
        @click="d.viewport?.fit()"
      >
        <Icon name="fit" />
      </button>
    </div>
    <div class="group">
      <button
        type="button"
        class="btn"
        :class="{ on: d.problemsOpen }"
        data-testid="toggle-problems"
        @click="d.problemsOpen = !d.problemsOpen"
      >
        <Icon name="alert" :size="16" /> Problems
        <span v-if="c.error" class="badge b-error">{{ c.error }}</span>
        <span v-if="c.warning" class="badge b-warning">{{ c.warning }}</span>
      </button>
      <button
        type="button"
        class="btn"
        :class="{ on: d.executionsOpen }"
        title="Executions history and step timelines"
        data-testid="toggle-executions"
        @click="d.toggleExecutions()"
      >
        <Icon name="list" :size="16" /> Executions
        <span v-if="d.scenarioExecutions.length > 0" class="badge b-exec-count" data-testid="executions-count">
          {{ d.scenarioExecutions.length }}
        </span>
      </button>
      <button
        type="button"
        class="btn"
        :disabled="d.validating"
        data-testid="validate"
        @click="d.validate()"
      >
        <Icon name="check" :size="16" /> Validate
      </button>
      <button
        type="button"
        class="btn"
        :disabled="d.saving"
        data-testid="save"
        @click="d.save()"
      >
        <Icon name="save" :size="16" /> Save draft
      </button>
      <button
        v-if="d.scenario?.status === 'in_review'"
        type="button"
        class="btn"
        :disabled="d.saving"
        data-testid="withdraw"
        @click="d.withdrawReview()"
      >
        Withdraw review
      </button>
      <button
        v-else
        type="button"
        class="btn primary"
        :disabled="d.saving || d.validating"
        data-testid="submit"
        @click="d.submitForReview()"
      >
        <Icon name="play" :size="14" /> Submit for review
      </button>
      <span
        class="launch-gate-wrap"
        :title="d.launchGate.reason"
        data-testid="launch-gate-wrap"
      >
        <button
          type="button"
          class="btn launch-btn"
          :disabled="!d.launchGate.enabled || d.opBusy"
          :title="d.launchGate.reason"
          :data-disabled-reason="!d.launchGate.enabled ? d.launchGate.reason : undefined"
          data-testid="open-launch"
          @click="d.openLaunchDialog()"
        >
          <Icon name="rocket" :size="15" /> Launch
        </button>
      </span>
    </div>
    <button
      type="button"
      class="icon-btn"
      title="Keyboard shortcuts (?)"
      aria-label="Keyboard shortcuts"
      data-testid="open-shortcuts"
      @click="d.openDialog('shortcuts')"
    >
      <Icon name="keyboard" />
    </button>
    <button
      v-if="authStore.state.nonProductionHeaderMode && !authStore.isAuthenticated.value"
      type="button"
      class="icon-btn"
      title="Identity"
      aria-label="Identity"
      data-testid="identity"
      @click="d.openDialog('identity')"
    >
      <Icon name="user" />
    </button>
  </header>
</template>
