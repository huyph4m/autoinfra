<script setup lang="ts">
import { computed, useId } from 'vue'
import { ConfirmDialog, ErrorBanner, StatusBadge } from '../../../shell'
import { resolveExtendEndIso, sanitizeRuntimeText, toDatetimeLocalValue } from '../model/execution'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
const uid = useId()
const instSelectId = `dsg-inst-select-${uid}`
const extendInputId = `dsg-extend-end-${uid}`

const inst = computed(() => d.activeInstance)
const actions = computed(() => d.instanceActions)

const formattedWindowEnd = computed(() => {
  const end = inst.value?.window_end
  if (!end) return null
  const ms = Date.parse(end)
  if (!Number.isFinite(ms)) return end
  return new Date(ms).toLocaleString(undefined, {
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
})

const safeWarnings = computed(() =>
  (inst.value?.warnings ?? []).map((w) => sanitizeRuntimeText(w)).filter(Boolean),
)

function bumpExtendHours(hours: number) {
  const currentEndMs = inst.value?.window_end ? Date.parse(inst.value.window_end) : Date.now()
  const baseMs = Number.isFinite(currentEndMs) ? currentEndMs : Date.now()
  d.extendDraftLocal = toDatetimeLocalValue(new Date(baseMs + hours * 3600_000))
  d.extendDraftError = null
}

async function onAcceptConfirm(payload: { reason: string }) {
  const pending = d.pendingConfirm
  if (!pending) return

  if (pending.kind === 'extend') {
    const check = resolveExtendEndIso(d.extendDraftLocal, inst.value?.window_end)
    if ('error' in check) {
      d.extendDraftError = check.error
      return
    }
    d.pendingConfirm = null
    await d.extendActiveInstance(check.newEndIso)
    return
  }

  d.pendingConfirm = null
  if (pending.kind === 'suspend') {
    await d.suspendActiveInstance()
  } else if (pending.kind === 'resume') {
    await d.resumeActiveInstance()
  } else if (pending.kind === 'reset') {
    await d.resetActiveInstance()
  } else if (pending.kind === 'redeploy' && pending.nodeId) {
    await d.redeployNode(pending.nodeId)
  } else if (pending.kind === 'teardown') {
    await d.teardownActiveInstance(payload.reason || 'closeout')
  } else if (pending.kind === 'force_cleanup') {
    await d.forceCleanupActiveInstance(payload.reason || 'operator_force_cleanup', pending.instanceId)
  }
}
</script>

<template>
  <div
    v-if="inst || d.runtimeError"
    class="instance-exec-bar"
    role="region"
    aria-label="Launched instance controls"
    data-testid="instance-execution-bar"
  >
    <div v-if="inst" class="instance-exec-main">
      <div class="instance-exec-meta">
        <template v-if="d.scenarioInstances.length > 1">
          <label :for="instSelectId" class="cr-sr-only">Active scenario instance</label>
          <select
            :id="instSelectId"
            class="instance-select"
            :value="inst.id"
            data-testid="instance-bar-select"
            @change="d.selectInstance(($event.target as HTMLSelectElement).value)"
          >
            <option v-for="item in d.scenarioInstances" :key="item.id" :value="item.id">
              {{ item.title }} ({{ item.id }} · {{ item.state }})
            </option>
          </select>
        </template>
        <strong v-else class="instance-exec-title" data-testid="instance-bar-title">
          {{ inst.title }}
          <code class="instance-exec-id">{{ inst.id }}</code>
        </strong>

        <StatusBadge :status="inst.state" data-testid="instance-bar-state" />

        <span
          v-if="d.streamConnectionState === 'open' || d.streamConnectionState === 'connecting'"
          class="stream-pill is-live"
          data-testid="instance-bar-stream"
          title="Subscribed to live per-node status stream"
        >
          ● live stream
        </span>

        <span v-if="formattedWindowEnd && inst.state !== 'archived'" class="instance-window-pill" data-testid="instance-bar-window">
          until {{ formattedWindowEnd }}
          <strong v-if="inst.extensions > 0" data-testid="instance-bar-extensions">
            · Extended ×{{ inst.extensions }}
          </strong>
        </span>

        <span
          v-if="safeWarnings.length > 0"
          class="instance-warn-pill"
          :title="safeWarnings.join(' | ')"
          data-testid="instance-bar-warnings"
        >
          {{ safeWarnings.length }} pre-flight warning(s)
        </span>
      </div>

      <div class="instance-exec-actions" role="group" aria-label="Instance lifecycle operations">
        <span :title="actions.suspend.reason">
          <button
            type="button"
            class="btn small"
            :disabled="!actions.suspend.enabled"
            :title="actions.suspend.reason"
            data-testid="instance-suspend"
            @click="d.promptLifecycleConfirm('suspend')"
          >
            <Icon name="pause" :size="14" /> Suspend
          </button>
        </span>

        <span :title="actions.resume.reason">
          <button
            type="button"
            class="btn small"
            :disabled="!actions.resume.enabled"
            :title="actions.resume.reason"
            data-testid="instance-resume"
            @click="d.promptLifecycleConfirm('resume')"
          >
            <Icon name="play" :size="14" /> Resume
          </button>
        </span>

        <span :title="actions.extend.reason">
          <button
            type="button"
            class="btn small"
            :disabled="!actions.extend.enabled"
            :title="actions.extend.reason"
            data-testid="instance-extend"
            @click="d.promptLifecycleConfirm('extend')"
          >
            <Icon name="clock" :size="14" /> Extend
          </button>
        </span>

        <span :title="actions.reset.reason">
          <button
            type="button"
            class="btn small"
            :disabled="!actions.reset.enabled"
            :title="actions.reset.reason"
            data-testid="instance-reset"
            @click="d.promptLifecycleConfirm('reset')"
          >
            <Icon name="refresh" :size="14" /> Reset
          </button>
        </span>

        <span :title="actions.teardown.reason">
          <button
            type="button"
            class="btn small danger"
            :disabled="!actions.teardown.enabled"
            :title="actions.teardown.reason"
            data-testid="instance-teardown"
            @click="d.promptLifecycleConfirm('teardown')"
          >
            <Icon name="trash" :size="14" /> Tear down
          </button>
        </span>

        <span
          v-if="(inst.state === 'failed' || inst.state === 'degraded') && actions.forceCleanup.enabled"
          :title="actions.forceCleanup.reason"
        >
          <button
            type="button"
            class="btn small danger"
            :title="actions.forceCleanup.reason"
            data-testid="instance-force-cleanup"
            @click="d.promptLifecycleConfirm('force_cleanup')"
          >
            Force clean-up
          </button>
        </span>

        <button
          type="button"
          class="btn small"
          data-testid="bar-open-executions"
          @click="d.toggleExecutions(true)"
        >
          <Icon name="list" :size="14" /> Executions
        </button>

        <button
          v-if="inst.state === 'archived'"
          type="button"
          class="icon-btn"
          title="Hide archived instance overlay"
          aria-label="Hide archived instance overlay"
          data-testid="instance-dismiss-overlay"
          @click="d.dismissInstanceOverlay()"
        >
          <Icon name="close" :size="15" />
        </button>
      </div>
    </div>

    <ErrorBanner
      v-if="d.runtimeError"
      :error="d.runtimeError"
      dismissible
      style="margin-top: 6px"
      data-testid="instance-runtime-error"
      @dismiss="d.runtimeError = null"
    />
  </div>

  <ConfirmDialog
    :open="Boolean(d.pendingConfirm)"
    :title="d.pendingConfirm?.title ?? ''"
    :message="d.pendingConfirm?.message ?? ''"
    :confirm-label="d.pendingConfirm?.confirmLabel"
    :tone="d.pendingConfirm?.tone ?? 'danger'"
    :require-text="d.pendingConfirm?.requireText"
    :require-reason="d.pendingConfirm?.requireReason"
    :reason-label="d.pendingConfirm?.reasonLabel"
    :reason-placeholder="d.pendingConfirm?.reasonPlaceholder"
    :busy="d.opBusy"
    @confirm="onAcceptConfirm"
    @cancel="d.cancelLifecycleConfirm()"
  >
    <div v-if="d.pendingConfirm?.kind === 'extend'" class="extend-confirm-slot" data-testid="extend-window-controls">
      <div class="launch-presets" role="group" aria-label="Extension presets" style="margin-bottom: 8px">
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          data-testid="extend-preset-1h"
          @click="bumpExtendHours(1)"
        >
          +1h
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          data-testid="extend-preset-2h"
          @click="bumpExtendHours(2)"
        >
          +2h
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          data-testid="extend-preset-4h"
          @click="bumpExtendHours(4)"
        >
          +4h
        </button>
      </div>
      <div class="cr-field" style="margin-bottom: 0">
        <label class="cr-field-label" :for="extendInputId">
          New window end <span class="cr-required-star" aria-hidden="true">*</span>
        </label>
        <input
          :id="extendInputId"
          v-model="d.extendDraftLocal"
          type="datetime-local"
          class="cr-input"
          required
          data-testid="extend-new-end"
          @input="d.extendDraftError = null"
        />
        <p v-if="d.extendDraftError" class="cr-field-error" role="alert" data-testid="extend-error">
          {{ d.extendDraftError }}
        </p>
      </div>
    </div>
  </ConfirmDialog>
</template>
