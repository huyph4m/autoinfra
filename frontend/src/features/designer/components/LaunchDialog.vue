<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { ApiError, ErrorBanner, ModalDialog, StatusBadge } from '../../../shell'
import {
  assessPreflight,
  defaultLaunchWindow,
  isCredentialLikeKey,
  resolveLaunchWindowIso,
  sanitizeRuntimeText,
  toDatetimeLocalValue,
  validateLaunchVariables,
  variableKindOf,
} from '../model/execution'
import { useDesigner } from '../state/designer'

const d = useDesigner()
const uid = useId()

const titleInputId = `dsg-launch-title-${uid}`
const startInputId = `dsg-launch-start-${uid}`
const endInputId = `dsg-launch-end-${uid}`
const connSelectId = `dsg-launch-conn-${uid}`
const jsonVarsId = `dsg-launch-vars-json-${uid}`

const instanceTitle = ref('')
const startLocal = ref('')
const endLocal = ref('')
const selectedConnection = ref('')
const varsMode = ref<'form' | 'json'>('form')
const formVars = ref<Record<string, unknown>>({})
const listTextVars = ref<Record<string, string>>({})
const jsonVarsText = ref('{}')
const jsonParseError = ref<string | null>(null)
const submitError = ref<ApiError | { code: string; message: string } | null>(null)

const isOpen = computed(() => d.dialog === 'launch')

const declaredVariables = computed<Record<string, unknown>>(() => {
  const raw = d.launchTargetTopology?.variables
  if (!raw || typeof raw !== 'object') return {}
  const out: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(raw)) {
    if (k === 'template' || k === 'template_version') continue
    out[k] = v
  }
  return out
})

const declaredKeys = computed(() => Object.keys(declaredVariables.value).sort())

function initializeDialogState() {
  submitError.value = null
  jsonParseError.value = null
  varsMode.value = 'form'
  const scnTitle = d.scenario?.title || d.meta.name || 'Scenario'
  instanceTitle.value = `${scnTitle} Run`
  const win = defaultLaunchWindow(Date.now(), 2)
  startLocal.value = win.startLocal
  endLocal.value = win.endLocal
  selectedConnection.value = ''

  const initVars: Record<string, unknown> = {}
  const initLists: Record<string, string> = {}
  for (const key of declaredKeys.value) {
    const defVal = declaredVariables.value[key]
    initVars[key] = defVal
    if (Array.isArray(defVal)) {
      initLists[key] = JSON.stringify(defVal)
    }
  }
  formVars.value = initVars
  listTextVars.value = initLists
  jsonVarsText.value = JSON.stringify(initVars, null, 2)
}

watch(
  isOpen,
  (open) => {
    if (open) {
      initializeDialogState()
    }
  },
  { immediate: true },
)

function applyDurationPreset(hours: number) {
  const parsedStart = Date.parse(startLocal.value)
  const baseMs = Number.isFinite(parsedStart) ? parsedStart : Date.now()
  if (!Number.isFinite(parsedStart)) {
    startLocal.value = toDatetimeLocalValue(new Date(baseMs))
  }
  endLocal.value = toDatetimeLocalValue(new Date(baseMs + hours * 3600_000))
}

function switchVarsMode(next: 'form' | 'json') {
  if (next === varsMode.value) return
  if (next === 'json') {
    jsonVarsText.value = JSON.stringify(formVars.value, null, 2)
    jsonParseError.value = null
  } else {
    try {
      const parsed = JSON.parse(jsonVarsText.value)
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        formVars.value = { ...(parsed as Record<string, unknown>) }
        jsonParseError.value = null
      }
    } catch {
      /* keep existing formVars */
    }
  }
  varsMode.value = next
}

function onFormVarChange(key: string, kind: ReturnType<typeof variableKindOf>, raw: unknown) {
  const next = { ...formVars.value }
  if (kind === 'boolean') {
    next[key] = Boolean(raw)
  } else if (kind === 'number') {
    const str = String(raw).trim()
    next[key] = str === '' ? NaN : Number(str)
  } else if (kind === 'list') {
    const str = String(raw)
    listTextVars.value = { ...listTextVars.value, [key]: str }
    try {
      next[key] = JSON.parse(str)
    } catch {
      next[key] = str
    }
  } else {
    next[key] = String(raw)
  }
  formVars.value = next
  jsonVarsText.value = JSON.stringify(next, null, 2)
}

const candidateVariables = computed<{
  data: Record<string, unknown> | null
  parseError: string | null
}>(() => {
  if (varsMode.value === 'form') {
    return { data: formVars.value, parseError: null }
  }
  const trimmed = jsonVarsText.value.trim()
  if (!trimmed) return { data: {}, parseError: null }
  try {
    const parsed = JSON.parse(trimmed)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return { data: null, parseError: 'Variables JSON must be a JSON object ({ ... }).' }
    }
    return { data: parsed as Record<string, unknown>, parseError: null }
  } catch (e) {
    return {
      data: null,
      parseError: `Invalid JSON: ${e instanceof Error ? e.message : String(e)}`,
    }
  }
})

const variablesResult = computed(() => {
  if (candidateVariables.value.parseError || !candidateVariables.value.data) {
    return {
      ok: false,
      values: {},
      errors: {} as Record<string, string>,
      summaryError: candidateVariables.value.parseError ?? 'Invalid variables.',
    }
  }
  //Preserve fixed template provenance variables untouched while validating user-editable variables
  const userValidation = validateLaunchVariables(
    declaredVariables.value,
    candidateVariables.value.data,
  )
  return userValidation
})

const windowCheck = computed(() => resolveLaunchWindowIso(startLocal.value, endLocal.value))
const windowError = computed(() => ('error' in windowCheck.value ? windowCheck.value.error : null))

const preflight = computed(() =>
  assessPreflight(selectedConnection.value || null, d.connections, d.integrations),
)

const canSubmit = computed(
  () =>
    !d.opBusy &&
    d.launchGate.enabled &&
    !preflight.value.blocked &&
    variablesResult.value.ok &&
    !windowError.value,
)

function integrationStatusLabel(connId: string): string {
  const integ = d.integrations.find((i) => i.id === connId)
  if (!integ) return ''
  if (integ.maintenance.enabled) return ' · maintenance'
  return ` · ${integ.status}`
}

async function onSubmit() {
  submitError.value = null
  if (!canSubmit.value) return
  const freshWindow = resolveLaunchWindowIso(startLocal.value, endLocal.value, Date.now())
  if ('error' in freshWindow) {
    submitError.value = { code: 'invalid_window', message: freshWindow.error }
    return
  }

  const fullVariables: Record<string, unknown> = {}
  const topoVars = d.launchTargetTopology?.variables ?? {}
  if ('template' in topoVars) fullVariables.template = topoVars.template
  if ('template_version' in topoVars) fullVariables.template_version = topoVars.template_version
  Object.assign(fullVariables, variablesResult.value.values)

  try {
    await d.launchFromCanvas({
      title: instanceTitle.value.trim() || d.scenario?.title || 'Scenario Instance',
      window: {
        start: freshWindow.start,
        end: freshWindow.end,
      },
      variables: fullVariables,
      connection: selectedConnection.value || null,
    })
  } catch (err) {
    if (err instanceof ApiError) {
      submitError.value = {
        code: sanitizeRuntimeText(err.code, 'launch_failed'),
        message: sanitizeRuntimeText(err.message, 'Launch failed.'),
      }
    } else {
      submitError.value = {
        code: 'launch_failed',
        message: sanitizeRuntimeText(
          err instanceof Error ? err.message : String(err),
          'Launch failed.',
        ),
      }
    }
  }
}
</script>

<template>
  <ModalDialog
    :open="isOpen"
    title="Launch Scenario Instance"
    wide
    test-id="launch-dialog"
    @close="d.closeDialog()"
  >
    <div v-if="d.scenario" class="launch-modal-content">
      <div class="launch-rev-summary" data-testid="launch-revision-badge">
        <div>
          <strong>{{ d.scenario.title }}</strong>
          <code class="launch-rev-id">{{ d.launchGate.revisionId }}</code>
        </div>
        <StatusBadge status="approved" label="Approved revision" />
      </div>

      <ErrorBanner
        v-if="submitError"
        :error="submitError"
        dismissible
        data-testid="launch-error-banner"
        @dismiss="submitError = null"
      />

      <!-- T50 Integration Pre-Flight Block / Warning Banners -->
      <div
        v-if="preflight.blocked"
        class="cr-banner cr-banner-danger"
        role="alert"
        data-testid="launch-preflight-block"
      >
        <div>
          <strong>Pre-flight blocked:</strong> {{ preflight.blockReason }}
        </div>
      </div>

      <div
        v-if="preflight.warnings.length > 0"
        class="cr-banner cr-banner-warning"
        role="status"
        data-testid="launch-preflight-warnings"
      >
        <div>
          <strong>Pre-flight warning:</strong>
          <ul style="margin: 4px 0 0 18px; padding: 0">
            <li v-for="(w, idx) in preflight.warnings" :key="idx">{{ w }}</li>
          </ul>
        </div>
      </div>

      <form id="dsg-launch-form" novalidate @submit.prevent="onSubmit">
        <div class="cr-field">
          <label class="cr-field-label" :for="titleInputId">Instance title</label>
          <input
            :id="titleInputId"
            v-model="instanceTitle"
            type="text"
            class="cr-input"
            maxlength="200"
            placeholder="Descriptive instance name"
            data-testid="launch-title-input"
          />
        </div>

        <div class="cr-field">
          <div class="launch-field-row">
            <span class="cr-field-label">Reservation window presets</span>
            <div class="launch-presets" role="group" aria-label="Window duration presets">
              <button
                type="button"
                class="cr-btn cr-btn-sm"
                data-testid="launch-preset-1h"
                @click="applyDurationPreset(1)"
              >
                1h
              </button>
              <button
                type="button"
                class="cr-btn cr-btn-sm"
                data-testid="launch-preset-2h"
                @click="applyDurationPreset(2)"
              >
                2h
              </button>
              <button
                type="button"
                class="cr-btn cr-btn-sm"
                data-testid="launch-preset-4h"
                @click="applyDurationPreset(4)"
              >
                4h
              </button>
              <button
                type="button"
                class="cr-btn cr-btn-sm"
                data-testid="launch-preset-8h"
                @click="applyDurationPreset(8)"
              >
                8h
              </button>
            </div>
          </div>

          <div class="launch-grid-2">
            <div>
              <label class="cr-field-label" :for="startInputId">
                Window start <span class="cr-required-star" aria-hidden="true">*</span>
              </label>
              <input
                :id="startInputId"
                v-model="startLocal"
                type="datetime-local"
                class="cr-input"
                required
                data-testid="launch-window-start"
              />
            </div>
            <div>
              <label class="cr-field-label" :for="endInputId">
                Window end <span class="cr-required-star" aria-hidden="true">*</span>
              </label>
              <input
                :id="endInputId"
                v-model="endLocal"
                type="datetime-local"
                class="cr-input"
                required
                data-testid="launch-window-end"
              />
            </div>
          </div>
          <p v-if="windowError" class="cr-field-error" role="alert" data-testid="launch-window-error">
            {{ windowError }}
          </p>
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="connSelectId">Target site / connection</label>
          <select
            :id="connSelectId"
            v-model="selectedConnection"
            class="cr-select"
            :disabled="d.loadingTargets"
            data-testid="launch-connection-select"
          >
            <option value="">Automatic site placement (default range provider)</option>
            <option v-for="conn in d.connections" :key="conn.id" :value="conn.id">
              {{ conn.name }} ({{ conn.connection_type }}{{ conn.status ? ` · ${conn.status}` : '' }}{{ integrationStatusLabel(conn.id) }})
            </option>
          </select>
          <p class="cr-field-desc">
            Credentials on saved connections remain write-only <code>secret://</code> references and are never exposed.
          </p>
        </div>

        <fieldset class="cr-fieldset" data-testid="launch-variables-section">
          <legend>Scenario Variables</legend>
          <div class="launch-vars-toolbar">
            <span class="cr-field-desc">
              {{
                declaredKeys.length > 0
                  ? `${declaredKeys.length} declared variable(s) — credential values must use secret:// references.`
                  : 'No runtime variables declared by this scenario (JSON editor available for verification).'
              }}
            </span>
            <div class="launch-presets" role="group" aria-label="Variable input mode">
              <button
                type="button"
                class="cr-btn cr-btn-sm"
                :class="{ 'cr-btn-primary': varsMode === 'form' }"
                data-testid="launch-vars-mode-form"
                @click="switchVarsMode('form')"
              >
                Fields
              </button>
              <button
                type="button"
                class="cr-btn cr-btn-sm"
                :class="{ 'cr-btn-primary': varsMode === 'json' }"
                data-testid="launch-vars-mode-json"
                @click="switchVarsMode('json')"
              >
                JSON
              </button>
            </div>
          </div>

          <template v-if="varsMode === 'form'">
            <p v-if="declaredKeys.length === 0" class="cr-field-desc" style="margin: 4px 0 0">
              Default scenario configuration will be used.
            </p>
            <div v-else class="launch-vars-list">
              <div v-for="key in declaredKeys" :key="key" class="cr-field" style="margin-bottom: 8px">
                <template v-if="variableKindOf(declaredVariables[key]) === 'boolean'">
                  <label class="launch-check-row" :for="`${uid}-var-${key}`">
                    <input
                      :id="`${uid}-var-${key}`"
                      type="checkbox"
                      :checked="Boolean(formVars[key])"
                      :data-testid="`launch-var-${key}`"
                      @change="
                        onFormVarChange(key, 'boolean', ($event.target as HTMLInputElement).checked)
                      "
                    />
                    <span>{{ key }}</span>
                  </label>
                </template>

                <template v-else-if="variableKindOf(declaredVariables[key]) === 'number'">
                  <label class="cr-field-label" :for="`${uid}-var-${key}`">{{ key }}</label>
                  <input
                    :id="`${uid}-var-${key}`"
                    type="number"
                    class="cr-input"
                    :value="Number.isFinite(formVars[key] as number) ? formVars[key] : ''"
                    :data-testid="`launch-var-${key}`"
                    @input="
                      onFormVarChange(key, 'number', ($event.target as HTMLInputElement).value)
                    "
                  />
                </template>

                <template v-else-if="variableKindOf(declaredVariables[key]) === 'list'">
                  <label class="cr-field-label" :for="`${uid}-var-${key}`">{{ key }} (JSON list)</label>
                  <input
                    :id="`${uid}-var-${key}`"
                    type="text"
                    class="cr-input"
                    :value="listTextVars[key] ?? '[]'"
                    :data-testid="`launch-var-${key}`"
                    @input="onFormVarChange(key, 'list', ($event.target as HTMLInputElement).value)"
                  />
                </template>

                <template v-else>
                  <label class="cr-field-label" :for="`${uid}-var-${key}`">
                    {{ key }}
                    <span
                      v-if="
                        variableKindOf(declaredVariables[key]) === 'secret' ||
                        isCredentialLikeKey(key)
                      "
                      class="launch-secret-hint"
                    >
                      (secret:// ref only)
                    </span>
                  </label>
                  <input
                    :id="`${uid}-var-${key}`"
                    type="text"
                    class="cr-input"
                    :placeholder="
                      variableKindOf(declaredVariables[key]) === 'secret' ||
                      isCredentialLikeKey(key)
                        ? 'secret://scope/name'
                        : ''
                    "
                    :value="String(formVars[key] ?? '')"
                    :data-testid="`launch-var-${key}`"
                    @input="
                      onFormVarChange(
                        key,
                        variableKindOf(declaredVariables[key]),
                        ($event.target as HTMLInputElement).value,
                      )
                    "
                  />
                </template>

                <p
                  v-if="variablesResult.errors[key]"
                  class="cr-field-error"
                  role="alert"
                  :data-testid="`launch-var-error-${key}`"
                >
                  {{ variablesResult.errors[key] }}
                </p>
              </div>
            </div>
          </template>

          <template v-else>
            <div class="cr-field" style="margin-bottom: 0">
              <label class="cr-field-label" :for="jsonVarsId">Variables JSON object</label>
              <textarea
                :id="jsonVarsId"
                v-model="jsonVarsText"
                rows="4"
                class="cr-textarea"
                style="font-family: var(--cr-mono); font-size: 12.5px"
                data-testid="launch-vars-json"
              />
              <p
                v-if="!variablesResult.ok && variablesResult.summaryError"
                class="cr-field-error"
                role="alert"
                data-testid="launch-vars-json-error"
              >
                {{ variablesResult.summaryError }}
              </p>
            </div>
          </template>
        </fieldset>
      </form>
    </div>

    <template #footer>
      <button
        type="button"
        class="cr-btn"
        :disabled="d.opBusy"
        data-testid="launch-cancel-btn"
        @click="d.closeDialog()"
      >
        Cancel
      </button>
      <button
        type="submit"
        form="dsg-launch-form"
        class="cr-btn cr-btn-primary"
        :disabled="!canSubmit"
        data-testid="launch-submit-btn"
      >
        {{ d.opBusy ? 'Launching…' : 'Launch instance' }}
      </button>
    </template>
  </ModalDialog>
</template>
