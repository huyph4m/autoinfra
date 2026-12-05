<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import {
  ApiError,
  ErrorBanner,
  ModalDialog,
  SchemaForm,
  StatusBadge,
  createIdempotencyKey,
  useConfirm,
  useToasts,
} from '../../../shell'
import { scenariosApi } from '../api'
import type { ConnectionOption, LaunchInstanceResponse, ScenarioView } from '../types'
import {
  defaultLaunchWindowStrings,
  extractEditableScenarioVariables,
  resolveLaunchWindowIso,
  scenarioVariablesToJsonSchema,
} from '../utils'

const props = defineProps<{
  open: boolean
  scenario: ScenarioView | null
}>()

const emit = defineEmits<{
  close: []
  launched: [payload: LaunchInstanceResponse]
}>()

const { confirm } = useConfirm()
const toasts = useToasts()

const uid = useId()
const titleInputId = `cr-launch-title-${uid}`
const startInputId = `cr-launch-start-${uid}`
const endInputId = `cr-launch-end-${uid}`
const connSelectId = `cr-launch-conn-${uid}`
const navTargetId = `cr-launch-nav-${uid}`

const instanceTitle = ref('')
const startLocal = ref('')
const endLocal = ref('')
const selectedConnection = ref('')
const variablesModel = ref<Record<string, unknown>>({})
const variablesValid = ref(true)
const connections = ref<ConnectionOption[]>([])
const loadingConnections = ref(false)
const busy = ref(false)
const errorState = ref<ApiError | { code: string; message: string } | null>(null)
const openAfterLaunch = ref<'instances' | 'detail'>('instances')

const variableSchema = computed(() =>
  scenarioVariablesToJsonSchema(props.scenario?.topology?.variables),
)

const hasEditableVariables = computed(
  () => Object.keys(variableSchema.value.properties ?? {}).length > 0,
)

const selectedConnObj = computed(() =>
  connections.value.find((c) => c.id === selectedConnection.value) ?? null,
)

watch(
  () => props.open,
  async (isOpen) => {
    if (!isOpen || !props.scenario) return
    errorState.value = null
    instanceTitle.value = `${props.scenario.title} Run`
    const win = defaultLaunchWindowStrings()
    startLocal.value = win.startLocal
    endLocal.value = win.endLocal
    selectedConnection.value = ''
    variablesModel.value = extractEditableScenarioVariables(props.scenario.topology?.variables)
    variablesValid.value = true

    loadingConnections.value = true
    try {
      const res = await scenariosApi.listConnections()
      connections.value = res.items
    } catch {
      connections.value = []
    } finally {
      loadingConnections.value = false
    }
  },
)

async function onSubmitLaunch() {
  if (!props.scenario || !props.scenario.latest_approved_revision_id) return
  errorState.value = null

  if (!variablesValid.value) {
    errorState.value = {
      code: 'launch_variables_invalid',
      message: 'Fix invalid scenario variable values before launching.',
    }
    return
  }

  const resolvedWin = resolveLaunchWindowIso(startLocal.value, endLocal.value)
  if ('error' in resolvedWin) {
    errorState.value = {
      code: 'invalid_window',
      message: resolvedWin.error,
    }
    return
  }

  const decision = await confirm({
    title: 'Launch scenario instance?',
    message: `Provision an isolated range instance from approved revision ${props.scenario.latest_approved_revision_id} of "${props.scenario.title}".`,
    confirmLabel: 'Launch instance',
    tone: 'primary',
  })
  if (!decision.confirmed) return

  busy.value = true
  try {
    const idempotencyKey = createIdempotencyKey('ins-launch')
    const launched = await scenariosApi.launchInstance(
      {
        scenario_id: props.scenario.id,
        revision_id: props.scenario.latest_approved_revision_id,
        window: resolvedWin,
        variables: hasEditableVariables.value ? variablesModel.value : {},
        connection: selectedConnection.value || null,
        title: instanceTitle.value.trim() || props.scenario.title,
      },
      idempotencyKey,
    )
    toasts.success(`Instance ${launched.instance.id} accepted for provisioning.`)
    emit('launched', launched)
  } catch (err) {
    if (err instanceof ApiError) {
      errorState.value = err
    } else if (err instanceof Error) {
      errorState.value = { code: 'launch_failed', message: err.message }
    }
  } finally {
    busy.value = false
  }
}

defineExpose({
  openAfterLaunch,
})
</script>

<template>
  <ModalDialog
    :open="props.open"
    title="Launch Scenario Instance"
    wide
    test-id="launch-instance-dialog"
    @close="emit('close')"
  >
    <div v-if="props.scenario" style="display: flex; flex-direction: column; gap: 12px">
      <div
        class="cr-banner cr-banner-info"
        style="align-items: center; justify-content: space-between"
      >
        <div>
          <strong>{{ props.scenario.title }}</strong>
          <span style="margin-left: 8px; font-family: var(--cr-mono); font-size: 12px">
            {{ props.scenario.latest_approved_revision_id }}
          </span>
        </div>
        <StatusBadge status="approved" label="Approved Revision" />
      </div>

      <ErrorBanner
        v-if="errorState"
        :error="errorState"
        dismissible
        @dismiss="errorState = null"
      />

      <form id="cr-launch-instance-form" novalidate @submit.prevent="onSubmitLaunch">
        <div class="cr-field">
          <label class="cr-field-label" :for="titleInputId">Instance title</label>
          <input
            :id="titleInputId"
            v-model="instanceTitle"
            type="text"
            class="cr-input"
            maxlength="200"
            placeholder="Optional descriptive instance title"
            data-testid="launch-title-input"
          />
        </div>

        <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px">
          <div class="cr-field">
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

          <div class="cr-field">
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

        <div class="cr-field">
          <label class="cr-field-label" :for="connSelectId">
            Target site / connection
          </label>
          <select
            :id="connSelectId"
            v-model="selectedConnection"
            class="cr-select"
            :disabled="loadingConnections"
            data-testid="launch-connection-select"
          >
            <option value="">Default site placement (compiler auto-select)</option>
            <option
              v-for="conn in connections"
              :key="conn.id"
              :value="conn.id"
            >
              {{ conn.name }} ({{ conn.connection_type }}{{ conn.status ? ` · ${conn.status}` : '' }})
            </option>
          </select>
          <p class="cr-field-desc">
            Select a saved provider connection or allow deterministic site placement. Credentials stay opaque as
            <code>secret://</code> references.
          </p>
          <div
            v-if="selectedConnObj?.last_probe && selectedConnObj.last_probe.status !== 'healthy'"
            class="cr-banner cr-banner-warning"
            style="margin-top: 6px"
            data-testid="launch-connection-probe-warning"
          >
            <span>
              Last integration probe status: <strong>{{ selectedConnObj.last_probe.status }}</strong>
              ({{ selectedConnObj.last_probe.reason }}). Down or maintenance integrations will fail closed before allocation.
            </span>
          </div>
        </div>

        <fieldset v-if="hasEditableVariables" class="cr-fieldset" data-testid="launch-variables-fieldset">
          <legend>Scenario Variables</legend>
          <SchemaForm
            v-model="variablesModel"
            :schema="variableSchema"
            :disabled="busy"
            @update:valid="(v) => (variablesValid = v)"
          />
        </fieldset>

        <div class="cr-field" style="margin-bottom: 0">
          <label class="cr-field-label" :for="navTargetId">After launch</label>
          <select
            :id="navTargetId"
            v-model="openAfterLaunch"
            class="cr-select"
            data-testid="launch-after-select"
          >
            <option value="instances">Open Instances fleet list (live stream)</option>
            <option value="detail">Open Instance detail workspace</option>
          </select>
        </div>
      </form>
    </div>

    <template #footer>
      <button
        type="button"
        class="cr-btn"
        :disabled="busy"
        data-testid="launch-cancel-btn"
        @click="emit('close')"
      >
        Cancel
      </button>
      <button
        type="submit"
        form="cr-launch-instance-form"
        class="cr-btn cr-btn-primary"
        :disabled="busy || !variablesValid"
        data-testid="launch-submit-btn"
      >
        {{ busy ? 'Launching…' : 'Launch Instance' }}
      </button>
    </template>
  </ModalDialog>
</template>
