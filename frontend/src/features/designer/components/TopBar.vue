<script setup lang="ts">
import { computed } from 'vue'
import { counts } from '../model/diagnostics'
import { useDesigner } from '../state/designer'
import { designerMode, outlineOpen, setDesignerMode, toggleOutline } from '../state/mode'
import Icon from './Icon.vue'

/**
 * Canvas toolbar (UX-AUDIT §8.8 CanvasToolbar, Direction C export 06): one bar with name, save
 * state, the Edit / Live switch, history and the state-following primary action (UX-023).
 */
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

// Primary follows state: unsaved → Save draft, saved draft → Submit for review, approved → Launch.
const primary = computed<'save' | 'submit' | 'launch'>(() => {
  if (d.dirty || !d.scenario) return 'save'
  if (d.scenario.status === 'approved' && d.launchGate.enabled) return 'launch'
  return 'submit'
})

const hasLiveRange = computed(() => Boolean(d.activeInstance))

function rename(e: Event) {
  const v = (e.target as HTMLInputElement).value.trim()
  if (v && v !== d.meta.name) d.setName(v)
  else (e.target as HTMLInputElement).value = d.meta.name
}
</script>

<template>
  <header class="topbar dsg-toolbar" data-testid="topbar">
    <div class="dsg-toolbar-left">
      <button
        type="button"
        class="icon-btn"
        :aria-pressed="outlineOpen"
        :aria-label="outlineOpen ? 'Hide outline' : 'Show outline'"
        :title="outlineOpen ? 'Hide outline' : 'Show outline'"
        data-testid="toggle-outline"
        @click="toggleOutline()"
      >
        <Icon name="panel-left" :size="18" />
      </button>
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
        class="status st-version"
        data-testid="scenario-version-pill"
        :title="`Scenario ${d.scenario.id} · content v${d.scenario.version} · layout v${d.scenario.layout_version}`"
      >
        v{{ d.scenario.version }}
      </span>
      <span v-if="d.dirty" class="dirty" title="Unsaved changes" data-testid="dirty">
        <span class="dirty-dot" aria-hidden="true" /> Unsaved changes
      </span>
      <span v-else-if="d.scenario" class="dsg-saved" data-testid="saved-state">
        <Icon name="check" :size="14" /> Saved
      </span>
      <span
        v-if="d.rangeState && designerMode === 'edit'"
        class="status st-live"
        data-testid="range-state"
        title="State of the instance provisioned from this scenario"
      >
        instance: {{ d.rangeState }}
      </span>
    </div>

    <div class="dsg-mode cr-segmented" role="radiogroup" aria-label="Designer mode" data-testid="designer-mode">
      <button
        type="button"
        role="radio"
        :aria-checked="designerMode === 'edit'"
        :tabindex="designerMode === 'edit' ? 0 : -1"
        data-testid="mode-edit"
        @click="setDesignerMode('edit')"
      >
        <Icon name="edit" :size="16" /> Edit
      </button>
      <button
        type="button"
        role="radio"
        :aria-checked="designerMode === 'live'"
        :tabindex="designerMode === 'live' ? 0 : -1"
        :disabled="!hasLiveRange"
        :title="hasLiveRange ? 'Runtime state and range controls' : 'Launch a range from this scenario to see it live'"
        data-testid="mode-live"
        @click="setDesignerMode('live')"
      >
        <Icon name="live" :size="16" /> Live
      </button>
    </div>

    <div class="dsg-toolbar-right">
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
      <span class="dsg-sep" aria-hidden="true" />
      <button
        type="button"
        class="btn btn-quiet btn-icon-only"
        :class="{ on: d.problemsOpen }"
        :aria-pressed="d.problemsOpen"
        title="Problems"
        data-testid="toggle-problems"
        @click="d.problemsOpen = !d.problemsOpen"
      >
        <Icon name="alert" :size="16" />
        <span class="cr-sr-only">Problems</span>
        <span v-if="c.error" class="badge b-error">{{ c.error }}</span>
        <span v-if="c.warning" class="badge b-warning">{{ c.warning }}</span>
      </button>
      <button
        type="button"
        class="btn btn-quiet btn-icon-only"
        :class="{ on: d.executionsOpen }"
        :aria-pressed="d.executionsOpen"
        title="Executions history and step timelines"
        data-testid="toggle-executions"
        @click="d.toggleExecutions()"
      >
        <Icon name="list" :size="16" />
        <span class="cr-sr-only">Executions</span>
        <span v-if="d.scenarioExecutions.length > 0" class="badge b-exec-count" data-testid="executions-count">
          {{ d.scenarioExecutions.length }}
        </span>
      </button>
      <button
        type="button"
        class="btn btn-quiet"
        :disabled="d.validating"
        data-testid="validate"
        @click="d.validate()"
      >
        <Icon name="check-circle" :size="16" /> Validate
      </button>
      <button
        type="button"
        class="btn btn-quiet"
        title="Revisions and diff"
        data-testid="open-revisions"
        @click="d.openDialog('revisions')"
      >
        <Icon name="history" :size="16" /> Revisions
      </button>
      <span class="dsg-sep" aria-hidden="true" />
      <button
        type="button"
        class="btn"
        :class="{ primary: primary === 'save' }"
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
        class="btn"
        :class="{ primary: primary === 'submit' }"
        :disabled="d.saving || d.validating"
        data-testid="submit"
        @click="d.submitForReview()"
      >
        <Icon name="arrow-right" :size="16" /> Submit for review
      </button>
      <span
        class="launch-gate-wrap"
        :title="d.launchGate.reason"
        data-testid="launch-gate-wrap"
      >
        <button
          type="button"
          class="btn launch-btn"
          :class="{ primary: primary === 'launch' }"
          :disabled="!d.launchGate.enabled || d.opBusy"
          :title="d.launchGate.reason"
          :data-disabled-reason="!d.launchGate.enabled ? d.launchGate.reason : undefined"
          data-testid="open-launch"
          @click="d.openLaunchDialog()"
        >
          <Icon name="rocket" :size="16" /> Launch
        </button>
      </span>
    </div>
  </header>
</template>
