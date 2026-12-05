<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { ApiError, ErrorBanner, ModalDialog, useAuth, useToasts } from '../../../shell'
import { knowledgeApi } from '../api/knowledgeApi'
import type { ConnectionOption, EntryView, LaunchEntryResponse } from '../model/types'

const props = defineProps<{
  open: boolean
  entry: EntryView
}>()

const emit = defineEmits<{
  close: []
  launched: [result: LaunchEntryResponse]
  needsApproval: [scenarioId: string]
}>()

const auth = useAuth()
const toasts = useToasts()
const baseId = useId()

const instanceTitle = ref('')
const startLocal = ref('')
const durationHours = ref<number>(4)
const selectedConnection = ref('')
const projectInput = ref('')
const variablesJson = ref('{}')
const connections = ref<ConnectionOption[]>([])

const launching = ref(false)
const apiError = ref<ApiError | { code?: string; message?: string } | null>(null)
const validationError = ref('')
const pendingApprovalScenarioId = ref<string | null>(null)

const canUseConnections = computed(() => auth.hasPermission('connection.use'))

function toDatetimeLocalValue(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

watch(
  () => props.open,
  async (isOpen) => {
    if (!isOpen) return
    apiError.value = null
    validationError.value = ''
    pendingApprovalScenarioId.value = null
    instanceTitle.value = `${props.entry.title} Instance`
    const start = new Date(Date.now() + 5 * 60_000)
    startLocal.value = toDatetimeLocalValue(start)
    durationHours.value = Math.max(
      1,
      Math.ceil((props.entry.estimated_duration_minutes ?? 120) / 60),
    )
    selectedConnection.value = ''
    variablesJson.value = '{}'

    if (canUseConnections.value) {
      try {
        const res = await knowledgeApi.listConnections()
        connections.value = res.items
      } catch {
        connections.value = []
      }
    }
  },
  { immediate: true },
)

async function onSubmit() {
  apiError.value = null
  validationError.value = ''
  pendingApprovalScenarioId.value = null

  const startDate = startLocal.value ? new Date(startLocal.value) : new Date(Date.now() + 5 * 60_000)
  if (Number.isNaN(startDate.getTime())) {
    validationError.value = 'Enter a valid reservation start date and time.'
    return
  }
  const hours = Number(durationHours.value)
  if (!Number.isFinite(hours) || hours <= 0 || hours > 720) {
    validationError.value = 'Duration must be between 1 and 720 hours.'
    return
  }
  const endDate = new Date(startDate.getTime() + hours * 3_600_000)

  let parsedVars: Record<string, unknown> = {}
  const trimmedVars = variablesJson.value.trim()
  if (trimmedVars.length > 0) {
    try {
      const candidate = JSON.parse(trimmedVars) as unknown
      if (!candidate || typeof candidate !== 'object' || Array.isArray(candidate)) {
        validationError.value = 'Variables must be a JSON object (e.g. {"workstation_count": 3}).'
        return
      }
      parsedVars = candidate as Record<string, unknown>
    } catch {
      validationError.value = 'Variables must be valid JSON.'
      return
    }
  }

  launching.value = true
  try {
    const res = await knowledgeApi.launchEntry(props.entry.id, {
      title: instanceTitle.value.trim() || null,
      window: {
        start: startDate.toISOString(),
        end: endDate.toISOString(),
      },
      connection: selectedConnection.value || null,
      project: projectInput.value.trim() || null,
      variables: parsedVars,
    })

    toasts.success(`Instance ${res.instance.id} (${res.instance.state}) launch started.`)
    emit('launched', res)
  } catch (err) {
    if (err instanceof ApiError && err.code === 'copy_needs_approval') {
      const createdScenarioId =
        typeof err.details?.scenario_id === 'string' ? err.details.scenario_id : null
      pendingApprovalScenarioId.value = createdScenarioId
    }
    apiError.value =
      err instanceof ApiError
        ? err
        : { code: 'launch_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    launching.value = false
  }
}
</script>

<template>
  <ModalDialog
    :open="props.open"
    title="Launch Scenario Instance"
    test-id="launch-entry-modal"
    @close="emit('close')"
  >
    <form id="kc-launch-form" @submit.prevent="onSubmit">
      <div v-if="apiError" style="margin-bottom: 14px">
        <ErrorBanner :error="apiError" dismissible @dismiss="apiError = null" />
      </div>

      <div
        v-if="pendingApprovalScenarioId"
        class="cr-banner cr-banner-warning"
        style="margin-bottom: 14px"
        data-testid="launch-needs-approval-banner"
      >
        <div style="display: flex; flex-direction: column; gap: 8px">
          <span>
            A private copy (<code>{{ pendingApprovalScenarioId }}</code>) was created in your
            workspace and requires scenario approval before launching.
          </span>
          <div>
            <button
              type="button"
              class="cr-btn cr-btn-sm cr-btn-primary"
              data-testid="launch-open-draft-btn"
              @click="emit('needsApproval', pendingApprovalScenarioId!)"
            >
              Open Copy in Designer
            </button>
          </div>
        </div>
      </div>

      <div
        v-if="validationError"
        class="cr-banner cr-banner-danger"
        role="alert"
        style="margin-bottom: 14px"
        data-testid="launch-validation-error"
      >
        <span>{{ validationError }}</span>
      </div>

      <div class="cr-field">
        <label class="cr-field-label" :for="`${baseId}-title`">Instance Title</label>
        <input
          :id="`${baseId}-title`"
          v-model="instanceTitle"
          type="text"
          maxlength="200"
          class="cr-input"
          data-testid="launch-title-input"
        />
      </div>

      <div class="kc-form-grid-2">
        <div class="cr-field">
          <label class="cr-field-label" :for="`${baseId}-start`">
            Window Start
            <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="`${baseId}-start`"
            v-model="startLocal"
            type="datetime-local"
            required
            class="cr-input"
            data-testid="launch-start-input"
          />
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="`${baseId}-duration`">
            Duration (hours)
            <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="`${baseId}-duration`"
            v-model.number="durationHours"
            type="number"
            min="1"
            max="720"
            required
            class="cr-input"
            data-testid="launch-duration-input"
          />
        </div>
      </div>

      <div class="kc-form-grid-2">
        <div class="cr-field">
          <label class="cr-field-label" :for="`${baseId}-connection`">Target Connection / Site</label>
          <select
            :id="`${baseId}-connection`"
            v-model="selectedConnection"
            class="cr-select"
            data-testid="launch-connection-select"
          >
            <option value="">Default site / automatic placement</option>
            <option v-for="conn in connections" :key="conn.id" :value="conn.id">
              {{ conn.name }} ({{ conn.connection_type }})
            </option>
          </select>
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="`${baseId}-project`">Project (optional)</label>
          <input
            :id="`${baseId}-project`"
            v-model="projectInput"
            type="text"
            maxlength="63"
            class="cr-input"
            placeholder="default"
            data-testid="launch-project-input"
          />
        </div>
      </div>

      <div class="cr-field" style="margin-bottom: 0">
        <label class="cr-field-label" :for="`${baseId}-vars`">Scenario Variables (JSON)</label>
        <textarea
          :id="`${baseId}-vars`"
          v-model="variablesJson"
          rows="3"
          class="cr-textarea kc-mono"
          data-testid="launch-variables-input"
        />
        <p class="cr-field-desc">
          Copies the pinned library snapshot (`{{ props.entry.revision_digest.slice(0, 18) }}…`) and
          provisions a dedicated range instance.
        </p>
      </div>
    </form>

    <template #footer>
      <button
        type="button"
        class="cr-btn"
        :disabled="launching"
        data-testid="launch-cancel-btn"
        @click="emit('close')"
      >
        Cancel
      </button>
      <button
        type="submit"
        form="kc-launch-form"
        class="cr-btn cr-btn-primary"
        :disabled="launching"
        data-testid="launch-submit-btn"
      >
        {{ launching ? 'Launching…' : 'Launch Instance' }}
      </button>
    </template>
  </ModalDialog>
</template>
