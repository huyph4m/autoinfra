<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, onUpdated, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRouter } from 'vue-router'
import {
  ApiError,
  ErrorBanner,
  FormField,
  LoadingState,
  ModalDialog,
  ShellIcon,
  StatusBadge,
  TagInput,
  WizardStepper,
  type WizardStepDef,
  pushToast,
  requestConfirmation,
  useAuth,
} from '../../../../shell'
import { fetchParsedInventorySites, fetchSettingItem, fetchSettingsStatus } from '../../api'
import SettingsBreadcrumb from '../../components/SettingsBreadcrumb.vue'
import SettingsRestartBanner from '../../components/SettingsRestartBanner.vue'
import type { SettingsStatusView } from '../../types'
import {
  createPlatformVCenterConnection,
  createVirtualizationPlatform,
  deleteConnectionQuietly,
  fetchPlatformTypes,
  fetchPlatforms,
  listPlatformVCenterConnections,
  pollVirtualizationPlatform,
  probePlatformCandidate,
  writeEncryptedSecret,
} from '../api'
import type {
  PlatformKind,
  PlatformPollView,
  PlatformTypeView,
  PlatformVisibility,
  ProbeUiState,
  WizardCredentialMode,
} from '../types'
import {
  DEFAULT_POLL_INTERVAL_SECONDS,
  MAX_POLL_INTERVAL_SECONDS,
  MIN_POLL_INTERVAL_SECONDS,
  computeProbeFingerprint,
  deriveNewCredentialSecretRef,
  envVarNamesForSecretRef,
  pickUniqueConnectionName,
  platformStatusLabel,
  platformStatusTone,
  resolveSecretRefStatus,
  validateMonitorEndpoint,
  validateNewCredentialFields,
  validatePlatformName,
  validatePlatformSecretRef,
  validatePollingInterval,
  validateVisibilityTenants,
} from '../validation'

const router = useRouter()
const auth = useAuth()

const loading = ref(true)
const loadError = ref<{ message: string; code?: string } | null>(null)
const status = ref<SettingsStatusView | null>(null)
const platformTypes = ref<PlatformTypeView[]>([])
const inventorySites = ref<string[]>([])
const knownTenants = ref<string[]>([])
const defaultPollSeconds = ref<number>(DEFAULT_POLL_INTERVAL_SECONDS)

const stepIndex = ref(0)
const wizardWrapRef = ref<HTMLElement | null>(null)

// Step 1 — Type (dynamically populated from API; preselected when 1 type is returned, D22)
const selectedKind = ref<PlatformKind | ''>('')

// Step 2 — Connection & credentials (A4.3 field order)
const platformName = ref('')
const nameTouched = ref(false)
const endpoint = ref('')
const endpointTouched = ref(false)
const tlsVerify = ref(true)
const caRef = ref('')
const caRefTouched = ref(false)
const linkedSite = ref('')

const credentialMode = ref<WizardCredentialMode>('reference')
const quickSelectedKnownRef = ref('')
const credentialRef = ref('')
const credentialRefTouched = ref(false)
const refUsername = ref('')

const newCredentialName = ref('')
const newUsername = ref('')
const newPassword = ref('')
const newConfirmPassword = ref('')
const newCredTouched = ref({
  credentialName: false,
  username: false,
  password: false,
  confirmPassword: false,
})

const probing = ref(false)
const probeState = ref<ProbeUiState | null>(null)
const writtenSecretFingerprint = ref<string | null>(null)

// Step 3 — Metrics & polling
const metricVmInventory = ref(true)
const metricUtilization = ref(true)
const metricAlarmsEvents = ref(true)
const pollingIntervalInput = ref(String(DEFAULT_POLL_INTERVAL_SECONDS))
const pollingIntervalEdited = ref(false)
const visibility = ref<PlatformVisibility>('platform_admins')
const sharedTenants = ref<string[]>([])
const visibilityTouched = ref(false)

// Finish confirmation & discovery result modals
const confirmFinishOpen = ref(false)
const submitting = ref(false)
const submitError = ref<{ message: string; code?: string } | null>(null)
const discoveryPoll = ref<PlatformPollView | null>(null)
const discoveryOpen = ref(false)
const allowLeaveWithoutPrompt = ref(false)

const encryptedSecretStoreAvailable = computed(() =>
  Boolean(status.value?.encrypted_secret_store_available),
)

watch(encryptedSecretStoreAvailable, (available) => {
  if (!available && credentialMode.value === 'new') {
    credentialMode.value = 'reference'
  }
})

const selectedType = computed<PlatformTypeView | null>(
  () => platformTypes.value.find((t) => t.kind === selectedKind.value) ?? null,
)

const knownPlatformSecretRefs = computed(() => {
  const all = status.value?.secret_references ?? []
  return all.filter((r) => !r.ref.startsWith('secret://tenants/'))
})

const currentProbeFingerprint = computed(() =>
  computeProbeFingerprint({
    kind: selectedKind.value,
    endpoint: endpoint.value,
    tlsVerify: tlsVerify.value,
    caRef: caRef.value,
    credentialMode: credentialMode.value,
    credentialRef: credentialRef.value,
    refUsername: refUsername.value,
    newCredentialName: newCredentialName.value,
    newUsername: newUsername.value,
    newPassword: newPassword.value,
    newConfirmPassword: newConfirmPassword.value,
  }),
)

// T78 c3: Changing endpoint, TLS, CA ref, or credential clears the test result immediately.
watch(currentProbeFingerprint, (fp) => {
  if (probeState.value && probeState.value.fingerprint !== fp) {
    probeState.value = null
  }
})

const nameIssue = computed(() => validatePlatformName(platformName.value))
const endpointIssue = computed(() => validateMonitorEndpoint(endpoint.value))
const caRefIssue = computed(() =>
  tlsVerify.value
    ? validatePlatformSecretRef(caRef.value, { allowEmpty: true, fieldLabel: 'CA reference' })
    : null,
)
const credentialRefIssue = computed(() => validatePlatformSecretRef(credentialRef.value))
const newCredentialValidation = computed(() =>
  validateNewCredentialFields({
    credentialName: newCredentialName.value,
    username: newUsername.value,
    password: newPassword.value,
    confirmPassword: newConfirmPassword.value,
  }),
)
const derivedNewSecretRef = computed(() => deriveNewCredentialSecretRef(newCredentialName.value))

const envVarNames = computed(() => envVarNamesForSecretRef(credentialRef.value))
const refResolutionInfo = computed(() =>
  resolveSecretRefStatus(
    credentialRef.value,
    status.value?.secret_references ?? [],
    probeState.value,
    currentProbeFingerprint.value,
  ),
)

const pollingIntervalIssue = computed(() => validatePollingInterval(pollingIntervalInput.value))
const visibilityIssue = computed(() =>
  validateVisibilityTenants(visibility.value, sharedTenants.value),
)

const canRunTestConnection = computed(() => {
  if (!selectedType.value) return false
  if (endpointIssue.value !== null) return false
  if (caRefIssue.value !== null) return false
  if (credentialMode.value === 'new') {
    if (!encryptedSecretStoreAvailable.value) return false
    return !newCredentialValidation.value.hasError
  }
  return credentialRefIssue.value === null
})

const probePassedForCurrentValues = computed(
  () =>
    probeState.value !== null &&
    probeState.value.kind === 'passed' &&
    probeState.value.fingerprint === currentProbeFingerprint.value,
)

const step1Valid = computed(() => selectedType.value !== null)
const step2Valid = computed(
  () =>
    nameIssue.value === null &&
    canRunTestConnection.value &&
    probePassedForCurrentValues.value,
)
const step3Valid = computed(
  () => pollingIntervalIssue.value === null && visibilityIssue.value === null,
)

const isNextDisabled = computed(() => {
  if (submitting.value || loading.value) return true
  if (stepIndex.value === 0) return !step1Valid.value
  if (stepIndex.value === 1) return !step2Valid.value
  if (stepIndex.value === 2) return !step3Valid.value
  return false
})

/**
 * Data snapshot passed to `WizardStepper` for Cancel confirmation (`hasEnteredData`).
 * Contains ONLY strings/arrays actually entered or modified by the user (no default booleans/numbers).
 */
const enteredDataForCancel = computed(() => ({
  name: platformName.value,
  endpoint: endpoint.value,
  caRef: caRef.value,
  linkedSite: linkedSite.value,
  credentialRef: credentialRef.value,
  refUsername: refUsername.value,
  newCredentialName: newCredentialName.value,
  newUsername: newUsername.value,
  newPassword: newPassword.value ? 'entered' : '',
  newConfirmPassword: newConfirmPassword.value ? 'entered' : '',
  sharedTenants: sharedTenants.value,
  tlsChanged: !tlsVerify.value ? 'changed' : '',
  intervalChanged: pollingIntervalEdited.value ? 'changed' : '',
  metricsChanged:
    !metricVmInventory.value || !metricUtilization.value || !metricAlarmsEvents.value
      ? 'changed'
      : '',
  visibilityChanged: visibility.value !== 'platform_admins' ? 'changed' : '',
}))

const hasDirtyInput = computed(() =>
  Object.values(enteredDataForCancel.value).some((v) =>
    Array.isArray(v) ? v.length > 0 : Boolean(v && v.trim()),
  ),
)

const wizardSteps = computed<WizardStepDef[]>(() => [
  {
    id: 'type',
    label: 'Type',
    validate: () => {
      if (!selectedType.value) {
        return 'Select a virtualization platform type to continue.'
      }
      return null
    },
  },
  {
    id: 'connection',
    label: 'Connection & credentials',
    validate: () => {
      nameTouched.value = true
      endpointTouched.value = true
      caRefTouched.value = true
      if (credentialMode.value === 'new') {
        newCredTouched.value = {
          credentialName: true,
          username: true,
          password: true,
          confirmPassword: true,
        }
      } else {
        credentialRefTouched.value = true
      }
      if (nameIssue.value) return `${nameIssue.value.message} (${nameIssue.value.code})`
      if (endpointIssue.value) return `${endpointIssue.value.message} (${endpointIssue.value.code})`
      if (caRefIssue.value) return `${caRefIssue.value.message} (${caRefIssue.value.code})`
      if (credentialMode.value === 'new') {
        const first = newCredentialValidation.value.firstError
        if (first) return `${first.message} (${first.code})`
      } else if (credentialRefIssue.value) {
        return `${credentialRefIssue.value.message} (${credentialRefIssue.value.code})`
      }
      if (!probePassedForCurrentValues.value) {
        return 'Test connection must pass for the current values on screen before advancing.'
      }
      return null
    },
  },
  {
    id: 'metrics',
    label: 'Metrics & polling',
    validate: () => {
      visibilityTouched.value = true
      if (pollingIntervalIssue.value) {
        return `${pollingIntervalIssue.value.message} (${pollingIntervalIssue.value.code})`
      }
      if (visibilityIssue.value) {
        return `${visibilityIssue.value.message} (${visibilityIssue.value.code})`
      }
      return null
    },
  },
])

function syncWizardNextButtonState() {
  const nextBtn = wizardWrapRef.value?.querySelector<HTMLButtonElement>(
    '[data-testid="wizard-next"]',
  )
  if (!nextBtn) return
  nextBtn.disabled = isNextDisabled.value
}

watch(
  [stepIndex, isNextDisabled, loading, probeState],
  () => {
    void nextTick(syncWizardNextButtonState)
  },
  { flush: 'post', immediate: true },
)

onUpdated(() => {
  syncWizardNextButtonState()
})

function clearSensitiveBuffers() {
  newPassword.value = ''
  newConfirmPassword.value = ''
}

onBeforeUnmount(() => {
  clearSensitiveBuffers()
})

function onPickKnownRef() {
  if (quickSelectedKnownRef.value) {
    credentialRef.value = quickSelectedKnownRef.value
    credentialRefTouched.value = true
  }
}

function onPollingIntervalInput(event: Event) {
  const target = event.target as HTMLInputElement
  pollingIntervalInput.value = target.value
  pollingIntervalEdited.value =
    target.value.trim() !== String(defaultPollSeconds.value)
}

const effectiveCredentialRef = computed(() =>
  credentialMode.value === 'new' ? derivedNewSecretRef.value : credentialRef.value.trim(),
)

const effectiveUsername = computed(() => {
  if (credentialMode.value === 'new') return newUsername.value.trim()
  return refUsername.value.trim() || 'svc-monitor@vsphere.local'
})

async function loadInitialData() {
  loading.value = true
  loadError.value = null
  try {
    const [typesResult, statusResult, platformsResult, parsedSitesResult, pollSettingResult, quotaSettingResult] =
      await Promise.all([
        fetchPlatformTypes(),
        fetchSettingsStatus().catch(() => null),
        fetchPlatforms().catch(() => null),
        fetchParsedInventorySites().catch(() => null),
        fetchSettingItem('virtualization_poll_seconds').catch(() => null),
        fetchSettingItem('tenant_quotas').catch(() => null),
      ])

    platformTypes.value = typesResult
    if (typesResult.length === 1) {
      selectedKind.value = typesResult[0].kind
    } else if (
      selectedKind.value &&
      !typesResult.some((item) => item.kind === selectedKind.value)
    ) {
      selectedKind.value = ''
    }

    status.value = statusResult

    // Prefill polling interval from Settings `virtualization_poll_seconds` (A4.3)
    const rawPoll = pollSettingResult?.effective_value
    if (
      typeof rawPoll === 'number' &&
      Number.isInteger(rawPoll) &&
      rawPoll >= MIN_POLL_INTERVAL_SECONDS &&
      rawPoll <= MAX_POLL_INTERVAL_SECONDS
    ) {
      defaultPollSeconds.value = rawPoll
      if (!pollingIntervalEdited.value) {
        pollingIntervalInput.value = String(rawPoll)
      }
    }

    // Populate optional linked inventory site choices from inventory-site platforms & parsed sites
    const siteSet = new Set<string>()
    for (const p of platformsResult?.items ?? []) {
      if (p.source === 'inventory_site' && p.linked_site) {
        siteSet.add(p.linked_site)
      }
    }
    for (const s of parsedSitesResult ?? []) {
      if (s.site) siteSet.add(s.site)
    }
    inventorySites.value = Array.from(siteSet).sort()

    // Populate tenant suggestions for shared visibility
    const tenantSet = new Set<string>()
    for (const t of auth.state.user?.tenants ?? []) {
      if (t) tenantSet.add(t)
    }
    const quotaVal = quotaSettingResult?.effective_value
    if (quotaVal && typeof quotaVal === 'object' && !Array.isArray(quotaVal)) {
      for (const k of Object.keys(quotaVal as Record<string, unknown>)) {
        if (k) tenantSet.add(k)
      }
    }
    knownTenants.value = Array.from(tenantSet).sort()
  } catch (err) {
    if (err instanceof ApiError) {
      loadError.value = { message: err.message, code: err.code }
    } else {
      loadError.value = { message: 'Failed to load virtualization platform setup metadata.' }
    }
  } finally {
    loading.value = false
    await nextTick(syncWizardNextButtonState)
  }
}

onMounted(() => {
  void loadInitialData()
})

async function runProbe() {
  endpointTouched.value = true
  caRefTouched.value = true
  if (credentialMode.value === 'new') {
    newCredTouched.value = {
      credentialName: true,
      username: true,
      password: true,
      confirmPassword: true,
    }
  } else {
    credentialRefTouched.value = true
  }

  if (!canRunTestConnection.value || !selectedType.value) {
    return
  }

  const fingerprintAtStart = currentProbeFingerprint.value
  probing.value = true
  submitError.value = null
  try {
    if (credentialMode.value === 'new' && encryptedSecretStoreAvailable.value) {
      await writeEncryptedSecret({
        ref: derivedNewSecretRef.value,
        username: newUsername.value.trim(),
        password: newPassword.value,
      })
      writtenSecretFingerprint.value = fingerprintAtStart
    }

    const outcome = await probePlatformCandidate({
      kind: selectedType.value.kind,
      endpoint: endpoint.value.trim(),
      credential_ref: effectiveCredentialRef.value,
      username:
        credentialMode.value === 'new'
          ? newUsername.value.trim()
          : refUsername.value.trim() || null,
      tls_verify: tlsVerify.value,
      ca_ref: tlsVerify.value && caRef.value.trim() ? caRef.value.trim() : null,
      real_vcenter_opted_in: true,
    })

    // Ignore stale response if the administrator changed inputs while the probe was in flight
    if (currentProbeFingerprint.value !== fingerprintAtStart) {
      return
    }

    if (outcome.ok) {
      probeState.value = {
        kind: 'passed',
        fingerprint: fingerprintAtStart,
        outcome,
      }
    } else {
      probeState.value = {
        kind: 'failed',
        fingerprint: fingerprintAtStart,
        status: outcome.status,
        code: outcome.reason,
        message: `Connection probe reported ${outcome.status}.`,
      }
    }
  } catch (err) {
    if (currentProbeFingerprint.value !== fingerprintAtStart) {
      return
    }
    if (err instanceof ApiError) {
      probeState.value = {
        kind: 'failed',
        fingerprint: fingerprintAtStart,
        status: 'error',
        code: err.code,
        message: err.message,
      }
    } else {
      probeState.value = {
        kind: 'failed',
        fingerprint: fingerprintAtStart,
        status: 'error',
        code: 'probe_failed',
        message: 'Connection probe failed unexpectedly.',
      }
    }
  } finally {
    probing.value = false
    await nextTick(syncWizardNextButtonState)
  }
}

function onWizardInvalid() {
  void nextTick(syncWizardNextButtonState)
}

function onWizardFinishRequested() {
  if (!step1Valid.value || !step2Valid.value || !step3Valid.value) return
  submitError.value = null
  confirmFinishOpen.value = true
}

async function onWizardCancel() {
  clearSensitiveBuffers()
  allowLeaveWithoutPrompt.value = true
  await router.push('/settings/virtualization')
}

async function confirmAndCreatePlatform() {
  if (!selectedType.value || submitting.value) return
  submitting.value = true
  submitError.value = null

  let newlyCreatedConnectionId: string | null = null
  try {
    const cleanEndpoint = endpoint.value.trim()
    const cleanName = platformName.value.trim()
    const cleanCa = tlsVerify.value && caRef.value.trim() ? caRef.value.trim() : null
    const parsedInterval = Number.parseInt(pollingIntervalInput.value.trim(), 10)
    const targetShared = visibility.value === 'shared' ? [...sharedTenants.value] : []

    if (
      credentialMode.value === 'new' &&
      encryptedSecretStoreAvailable.value &&
      writtenSecretFingerprint.value !== currentProbeFingerprint.value
    ) {
      await writeEncryptedSecret({
        ref: derivedNewSecretRef.value,
        username: newUsername.value.trim(),
        password: newPassword.value,
      })
      writtenSecretFingerprint.value = currentProbeFingerprint.value
    }

    const existingConns = await listPlatformVCenterConnections().catch(() => [])
    const connectionName = pickUniqueConnectionName(
      cleanName,
      existingConns.map((c) => c.name),
    )

    const createdConn = await createPlatformVCenterConnection({
      name: connectionName,
      connection_type: selectedType.value.connection_type,
      endpoint: cleanEndpoint,
      username: effectiveUsername.value,
      credential_ref: effectiveCredentialRef.value,
      tls_verify: tlsVerify.value,
      ca_ref: cleanCa,
      shared_with: targetShared,
    })
    newlyCreatedConnectionId = createdConn.id

    const createdPlatform = await createVirtualizationPlatform({
      name: cleanName,
      kind: selectedType.value.kind,
      connection_id: createdConn.id,
      linked_site: linkedSite.value || null,
      visibility: visibility.value,
      shared_with: targetShared,
      polling_interval_seconds: pollingIntervalEdited.value ? parsedInterval : null,
      metric_groups: {
        capacity: true,
        vm_inventory: metricVmInventory.value,
        utilization_history: metricUtilization.value,
        alarms_and_events: metricAlarmsEvents.value,
      },
      real_vcenter_opted_in: true,
      confirm_endpoint: cleanEndpoint,
    })

    // Once platform record exists, do not roll back its connection on any subsequent poll hiccup.
    newlyCreatedConnectionId = null
    clearSensitiveBuffers()

    const pollResult = await pollVirtualizationPlatform(createdPlatform.id)
    confirmFinishOpen.value = false
    discoveryPoll.value = pollResult
    discoveryOpen.value = true
    pushToast(
      pollResult.succeeded
        ? `Registered ${createdPlatform.name}: discovered ${pollResult.cluster_count} cluster(s), ${pollResult.host_count} ESXi host(s), ${pollResult.datastore_count} datastore(s), and ${pollResult.vm_count} VM(s).`
        : `Registered ${createdPlatform.name}; initial poll reported ${pollResult.error_code ?? 'an error'}.`,
      {
        tone: pollResult.succeeded ? 'success' : 'warning',
        code: pollResult.error_code ?? undefined,
      },
    )
  } catch (err) {
    if (newlyCreatedConnectionId) {
      await deleteConnectionQuietly(newlyCreatedConnectionId)
    }
    if (err instanceof ApiError) {
      submitError.value = { message: err.message, code: err.code }
    } else {
      submitError.value = {
        message: 'Failed to complete virtualization platform registration.',
        code: 'registration_failed',
      }
    }
  } finally {
    submitting.value = false
    await nextTick(syncWizardNextButtonState)
  }
}

async function closeDiscoveryAndReturn() {
  discoveryOpen.value = false
  allowLeaveWithoutPrompt.value = true
  await router.push('/settings/virtualization')
}

onBeforeRouteLeave(async () => {
  if (allowLeaveWithoutPrompt.value || discoveryOpen.value || !hasDirtyInput.value) {
    clearSensitiveBuffers()
    return true
  }
  const res = await requestConfirmation({
    title: 'Discard entered data?',
    message: 'Leaving this wizard will discard the information you have entered. Nothing has been created.',
    confirmLabel: 'Discard',
    cancelLabel: 'Keep editing',
    tone: 'danger',
  })
  if (res.confirmed) {
    clearSensitiveBuffers()
    return true
  }
  return false
})
</script>

<template>
  <div class="cr-virt-wizard-view" data-testid="settings-virtualization-wizard-view">
    <SettingsBreadcrumb
      section="VIRTUALIZATION & INFRASTRUCTURE"
      current="Add a virtualization platform"
    />

    <div class="cr-page-header">
      <div>
        <h1>Add a virtualization platform</h1>
        <p>
          Register a read-only virtualization platform for capacity, host, datastore, and VM
          monitoring. Provisioning sites remain configured in the inventory file.
        </p>
      </div>
      <router-link
        to="/settings/virtualization"
        class="cr-btn"
        data-testid="wizard-back-to-list"
      >
        All virtualization platforms
      </router-link>
    </div>

    <SettingsRestartBanner :pending-restarts="status?.pending_restarts ?? []" />

    <ErrorBanner
      v-if="loadError"
      :message="loadError.message"
      :code="loadError.code"
      retry-label="Retry"
      @retry="loadInitialData"
    />

    <div v-else-if="loading" class="cr-card">
      <LoadingState label="Loading virtualization platform types…" />
    </div>

    <div v-else ref="wizardWrapRef" class="cr-card cr-virt-wizard-card">
      <WizardStepper
        v-model="stepIndex"
        :steps="wizardSteps"
        :data="enteredDataForCancel"
        :busy="submitting"
        finish-label="Finish"
        @finish="onWizardFinishRequested"
        @cancel="onWizardCancel"
        @invalid="onWizardInvalid"
      >
        <!-- Step 1: Type -->
        <template #type>
          <fieldset class="cr-virt-type-fieldset">
            <legend class="cr-virt-section-legend">
              Choose the virtualization platform type to monitor
            </legend>
            <p class="cr-field-desc" style="margin-bottom: 12px">
              Available platform types are loaded from the platform registry.
            </p>

            <p
              v-if="platformTypes.length === 0"
              class="cr-field-error"
              role="alert"
              data-testid="wizard-no-platform-types"
            >
              No virtualization platform types are currently offered by the server.
            </p>

            <div v-else class="cr-virt-type-grid" data-testid="wizard-type-tiles">
              <label
                v-for="pt in platformTypes"
                :key="pt.kind"
                class="cr-virt-type-tile"
                :class="{ 'is-selected': selectedKind === pt.kind }"
                :data-testid="`wizard-type-tile-${pt.kind}`"
              >
                <input
                  v-model="selectedKind"
                  type="radio"
                  name="virtualization-platform-kind"
                  class="cr-sr-only"
                  :value="pt.kind"
                  :data-testid="`wizard-type-radio-${pt.kind}`"
                />
                <span class="cr-virt-type-icon" aria-hidden="true">
                  <ShellIcon :name="pt.icon || 'virtualization'" :size="22" />
                </span>
                <span class="cr-virt-type-content">
                  <span class="cr-virt-type-title-row">
                    <strong class="cr-virt-type-name">{{ pt.name }}</strong>
                    <span
                      v-if="selectedKind === pt.kind"
                      class="cr-status-badge cr-tone-success"
                      data-testid="wizard-type-selected-badge"
                    >
                      Selected
                    </span>
                  </span>
                  <span class="cr-virt-type-desc">{{ pt.description }}</span>
                </span>
              </label>
            </div>
          </fieldset>
        </template>

        <!-- Step 2: Connection & credentials -->
        <template #connection>
          <div class="cr-virt-step-form" data-testid="wizard-step2-form">
            <FormField
              v-slot="field"
              label="Name"
              required
              help="Human-readable name shown on the Virtualization and Operations dashboards."
              :error="nameTouched ? (nameIssue?.message ?? '') : ''"
              :code="nameTouched ? (nameIssue?.code ?? '') : ''"
            >
              <input
                :id="field.id"
                v-model="platformName"
                type="text"
                class="cr-input"
                :class="{ invalid: field.invalid }"
                maxlength="100"
                autocomplete="off"
                placeholder="lab-west vCenter"
                :aria-describedby="field.describedby"
                :aria-invalid="field.invalid || undefined"
                data-testid="wizard-name-input"
                @blur="nameTouched = true"
              />
            </FormField>

            <FormField
              v-slot="field"
              label="IP address / hostname"
              required
              help="Enter host or host:port only — no URL scheme (https://), path (/sdk), or user information."
              :error="(endpointTouched || endpoint.length > 0) ? (endpointIssue?.message ?? '') : ''"
              :code="(endpointTouched || endpoint.length > 0) ? (endpointIssue?.code ?? '') : ''"
            >
              <input
                :id="field.id"
                v-model="endpoint"
                type="text"
                class="cr-input"
                :class="{ invalid: field.invalid }"
                maxlength="260"
                autocomplete="off"
                placeholder="vcenter-west.lab.internal"
                :aria-describedby="field.describedby"
                :aria-invalid="field.invalid || undefined"
                data-testid="wizard-endpoint-input"
                @blur="endpointTouched = true"
              />
            </FormField>

            <div class="cr-virt-tls-row">
              <div class="cr-virt-tls-check">
                <label class="cr-checkbox-row" for="cr-virt-tls-verify">
                  <input
                    id="cr-virt-tls-verify"
                    v-model="tlsVerify"
                    type="checkbox"
                    data-testid="wizard-tls-verify"
                  />
                  <span>Verify TLS certificate</span>
                </label>
                <p class="cr-field-desc">
                  Recommended. Verifies the vCenter server certificate on every poll.
                </p>
              </div>

              <div class="cr-virt-tls-ca">
                <FormField
                  v-slot="field"
                  label="CA reference"
                  help="Optional secret:// reference to a custom PEM CA bundle when TLS verification is on."
                  :error="(caRefTouched || caRef.length > 0) ? (caRefIssue?.message ?? '') : ''"
                  :code="(caRefTouched || caRef.length > 0) ? (caRefIssue?.code ?? '') : ''"
                >
                  <input
                    :id="field.id"
                    v-model="caRef"
                    type="text"
                    class="cr-input"
                    :class="{ invalid: field.invalid }"
                    :disabled="!tlsVerify"
                    maxlength="260"
                    autocomplete="off"
                    placeholder="secret://vcenter/ca"
                    :aria-describedby="field.describedby"
                    :aria-invalid="field.invalid || undefined"
                    data-testid="wizard-ca-ref-input"
                    @blur="caRefTouched = true"
                  />
                </FormField>
              </div>
            </div>

            <FormField
              v-slot="field"
              label="Linked inventory site"
              help="Optional. Associate this monitored platform with an existing site in the inventory file."
            >
              <select
                :id="field.id"
                v-model="linkedSite"
                class="cr-select"
                :aria-describedby="field.describedby"
                data-testid="wizard-linked-site-select"
              >
                <option value="">None (monitor-only)</option>
                <option v-for="site in inventorySites" :key="site" :value="site">
                  {{ site }}
                </option>
              </select>
            </FormField>

            <fieldset class="cr-fieldset cr-virt-cred-fieldset" data-testid="wizard-credential-fieldset">
              <legend>CREDENTIAL</legend>

              <FormField
                v-if="encryptedSecretStoreAvailable"
                v-slot="field"
                label="Select credential"
                help="Choose an operator-provisioned secret:// reference or enter a write-only credential into the encrypted secret store."
              >
                <select
                  :id="field.id"
                  v-model="credentialMode"
                  class="cr-select"
                  :aria-describedby="field.describedby"
                  data-testid="wizard-credential-mode"
                >
                  <option value="reference">Existing secret:// reference</option>
                  <option value="new">New credential</option>
                </select>
              </FormField>

              <!-- Existing secret:// reference mode (default, D18) -->
              <template v-if="credentialMode === 'reference'">
                <FormField
                  v-if="knownPlatformSecretRefs.length > 0"
                  v-slot="field"
                  label="Known platform secret references"
                  help="Optional quick-fill from references currently tracked by Settings."
                >
                  <select
                    :id="field.id"
                    v-model="quickSelectedKnownRef"
                    class="cr-select"
                    :aria-describedby="field.describedby"
                    data-testid="wizard-known-ref-select"
                    @change="onPickKnownRef"
                  >
                    <option value="">Type a custom secret:// reference below…</option>
                    <option
                      v-for="item in knownPlatformSecretRefs"
                      :key="item.ref"
                      :value="item.ref"
                    >
                      {{ item.ref }} ({{ item.resolved ? 'resolved' : 'unresolved' }})
                    </option>
                  </select>
                </FormField>

                <FormField
                  v-slot="field"
                  label="Credential reference"
                  required
                  help="Platform-scoped secret:// reference (for example secret://vcenter/lab/west). Secret values are never stored on connections."
                  :error="
                    (credentialRefTouched || credentialRef.length > 0)
                      ? (credentialRefIssue?.message ?? '')
                      : ''
                  "
                  :code="
                    (credentialRefTouched || credentialRef.length > 0)
                      ? (credentialRefIssue?.code ?? '')
                      : ''
                  "
                >
                  <input
                    :id="field.id"
                    v-model="credentialRef"
                    type="text"
                    class="cr-input"
                    :class="{ invalid: field.invalid }"
                    maxlength="260"
                    autocomplete="off"
                    placeholder="secret://vcenter/lab/west"
                    :aria-describedby="field.describedby"
                    :aria-invalid="field.invalid || undefined"
                    data-testid="wizard-credential-ref"
                    @blur="credentialRefTouched = true"
                  />
                </FormField>

                <div
                  v-if="envVarNames || refResolutionInfo"
                  class="cr-virt-ref-status-box"
                  data-testid="wizard-ref-env-box"
                >
                  <div v-if="envVarNames" class="cr-virt-ref-vars">
                    <span class="cr-virt-ref-vars-title">Supplying environment variables:</span>
                    <div class="cr-virt-ref-var-list">
                      <code class="cr-virt-mono" data-testid="wizard-ref-username-var">{{
                        envVarNames.usernameVariable
                      }}</code>
                      <code class="cr-virt-mono" data-testid="wizard-ref-password-var">{{
                        envVarNames.passwordVariable
                      }}</code>
                    </div>
                  </div>
                  <div
                    v-if="refResolutionInfo"
                    class="cr-virt-ref-resolution"
                    data-testid="wizard-ref-resolution"
                  >
                    <StatusBadge
                      :status="refResolutionInfo.state"
                      :tone="refResolutionInfo.tone"
                      :label="refResolutionInfo.label"
                    />
                    <span class="cr-virt-ref-detail">{{ refResolutionInfo.detail }}</span>
                  </div>
                </div>

                <FormField
                  v-slot="field"
                  label="Service account user name"
                  help="Optional in reference mode (defaults to svc-monitor@vsphere.local if left blank); recorded as non-secret connection metadata."
                >
                  <input
                    :id="field.id"
                    v-model="refUsername"
                    type="text"
                    class="cr-input"
                    maxlength="120"
                    autocomplete="off"
                    placeholder="svc-wizard@vsphere.local"
                    :aria-describedby="field.describedby"
                    data-testid="wizard-ref-username"
                  />
                </FormField>
              </template>

              <!-- New credential mode (rendered ONLY when encrypted_secret_store_available === true, D18 / T72) -->
              <template v-else-if="encryptedSecretStoreAvailable">
                <FormField
                  v-slot="field"
                  label="Credential name"
                  required
                  :help="
                    derivedNewSecretRef
                      ? `Stored write-only under ${derivedNewSecretRef}.`
                      : 'Identifier used to derive the secret://vcenter/... reference.'
                  "
                  :error="
                    (newCredTouched.credentialName || newCredentialName.length > 0)
                      ? (newCredentialValidation.credentialName?.message ?? '')
                      : ''
                  "
                  :code="
                    (newCredTouched.credentialName || newCredentialName.length > 0)
                      ? (newCredentialValidation.credentialName?.code ?? '')
                      : ''
                  "
                >
                  <input
                    :id="field.id"
                    v-model="newCredentialName"
                    type="text"
                    class="cr-input"
                    :class="{ invalid: field.invalid }"
                    maxlength="64"
                    autocomplete="off"
                    placeholder="lab-west-readonly"
                    :aria-describedby="field.describedby"
                    :aria-invalid="field.invalid || undefined"
                    data-testid="wizard-new-cred-name"
                    @blur="newCredTouched.credentialName = true"
                  />
                </FormField>

                <FormField
                  v-slot="field"
                  label="User name"
                  required
                  help="Read-only vCenter service account user name."
                  :error="
                    (newCredTouched.username || newUsername.length > 0)
                      ? (newCredentialValidation.username?.message ?? '')
                      : ''
                  "
                  :code="
                    (newCredTouched.username || newUsername.length > 0)
                      ? (newCredentialValidation.username?.code ?? '')
                      : ''
                  "
                >
                  <input
                    :id="field.id"
                    v-model="newUsername"
                    type="text"
                    class="cr-input"
                    :class="{ invalid: field.invalid }"
                    maxlength="120"
                    autocomplete="off"
                    placeholder="svc-readonly@vsphere.local"
                    :aria-describedby="field.describedby"
                    :aria-invalid="field.invalid || undefined"
                    data-testid="wizard-new-cred-username"
                    @blur="newCredTouched.username = true"
                  />
                </FormField>

                <FormField
                  v-slot="field"
                  label="Password"
                  required
                  help="Write-only: masked, never pre-filled, and never displayed again."
                  :error="
                    newCredTouched.password
                      ? (newCredentialValidation.password?.message ?? '')
                      : ''
                  "
                  :code="
                    newCredTouched.password
                      ? (newCredentialValidation.password?.code ?? '')
                      : ''
                  "
                >
                  <input
                    :id="field.id"
                    v-model="newPassword"
                    type="password"
                    class="cr-input"
                    :class="{ invalid: field.invalid }"
                    autocomplete="new-password"
                    :aria-describedby="field.describedby"
                    :aria-invalid="field.invalid || undefined"
                    data-testid="wizard-new-cred-password"
                    @blur="newCredTouched.password = true"
                  />
                </FormField>

                <FormField
                  v-slot="field"
                  label="Confirm password"
                  required
                  help="Re-enter the password to prevent typos."
                  :error="
                    (newCredTouched.confirmPassword || newConfirmPassword.length > 0)
                      ? (newCredentialValidation.confirmPassword?.message ?? '')
                      : ''
                  "
                  :code="
                    (newCredTouched.confirmPassword || newConfirmPassword.length > 0)
                      ? (newCredentialValidation.confirmPassword?.code ?? '')
                      : ''
                  "
                >
                  <input
                    :id="field.id"
                    v-model="newConfirmPassword"
                    type="password"
                    class="cr-input"
                    :class="{ invalid: field.invalid }"
                    autocomplete="new-password"
                    :aria-describedby="field.describedby"
                    :aria-invalid="field.invalid || undefined"
                    data-testid="wizard-new-cred-confirm"
                    @blur="newCredTouched.confirmPassword = true"
                  />
                </FormField>
              </template>
            </fieldset>

            <!-- Test connection & probe outcome -->
            <div class="cr-virt-probe-bar">
              <button
                type="button"
                class="cr-btn"
                :disabled="probing || !canRunTestConnection"
                data-testid="wizard-test-connection"
                @click="runProbe"
              >
                <ShellIcon name="integrations" :size="16" />
                <span>{{ probing ? 'Testing connection…' : 'Test connection' }}</span>
              </button>

              <div
                v-if="probeState && probeState.kind === 'passed'"
                class="cr-banner cr-virt-probe-ok"
                role="status"
                data-testid="wizard-probe-result"
                data-probe-ok="true"
              >
                <ShellIcon name="check" :size="16" />
                <div>
                  <strong>
                    OK — vCenter {{ probeState.outcome.product_version || 'verified' }},
                    {{ probeState.outcome.latency_ms }} ms
                  </strong>
                  <span
                    v-if="probeState.outcome.simulated"
                    class="cr-status-badge cr-tone-info"
                    style="margin-left: 8px"
                    data-testid="wizard-probe-simulated"
                  >
                    Simulated
                  </span>
                  <span
                    v-if="probeState.outcome.reason !== 'ok'"
                    class="cr-virt-probe-sub"
                  >
                    ({{ probeState.outcome.status }}:
                    <code class="cr-virt-mono">{{ probeState.outcome.reason }}</code>)
                  </span>
                </div>
              </div>

              <div
                v-else-if="probeState && probeState.kind === 'failed'"
                class="cr-banner cr-banner-danger"
                role="alert"
                data-testid="wizard-probe-result"
                data-probe-ok="false"
              >
                <ShellIcon name="error" :size="16" />
                <div class="cr-virt-probe-fail-body">
                  <span>
                    Probe failed — status
                    <strong data-testid="wizard-probe-status">{{ probeState.status }}</strong>:
                    {{ probeState.message }}
                  </span>
                  <code class="cr-error-code" data-testid="wizard-probe-error-code">{{
                    probeState.code
                  }}</code>
                </div>
              </div>

              <span v-else class="cr-field-desc" data-testid="wizard-probe-hint">
                Test connection must pass for the current values before Next unlocks.
              </span>
            </div>
          </div>
        </template>

        <!-- Step 3: Metrics & polling -->
        <template #metrics>
          <div class="cr-virt-step-form" data-testid="wizard-step3-form">
            <fieldset class="cr-fieldset">
              <legend>Telemetry groups to collect</legend>
              <div class="cr-virt-metrics-list">
                <div class="cr-virt-metric-item">
                  <label class="cr-checkbox-row" for="cr-virt-metric-capacity">
                    <input
                      id="cr-virt-metric-capacity"
                      type="checkbox"
                      checked
                      disabled
                      data-testid="wizard-metric-capacity"
                    />
                    <span>Capacity (clusters, ESXi hosts, datastores — always on)</span>
                  </label>
                  <p class="cr-field-desc">
                    Core physical cores, CPU, memory, and datastore capacity roll-ups.
                  </p>
                </div>

                <div class="cr-virt-metric-item">
                  <label class="cr-checkbox-row" for="cr-virt-metric-vms">
                    <input
                      id="cr-virt-metric-vms"
                      v-model="metricVmInventory"
                      type="checkbox"
                      data-testid="wizard-metric-vms"
                    />
                    <span>VM inventory</span>
                  </label>
                  <p class="cr-field-desc">
                    Folder paths, power state, vCPU, RAM, storage, running time, and reservation-to-instance mapping.
                  </p>
                </div>

                <div class="cr-virt-metric-item">
                  <label class="cr-checkbox-row" for="cr-virt-metric-utilization">
                    <input
                      id="cr-virt-metric-utilization"
                      v-model="metricUtilization"
                      type="checkbox"
                      data-testid="wizard-metric-utilization"
                    />
                    <span>Utilization history</span>
                  </label>
                  <p class="cr-field-desc">
                    Time-series CPU, memory, and datastore usage samples for trend charts.
                  </p>
                </div>

                <div class="cr-virt-metric-item">
                  <label class="cr-checkbox-row" for="cr-virt-metric-alarms">
                    <input
                      id="cr-virt-metric-alarms"
                      v-model="metricAlarmsEvents"
                      type="checkbox"
                      data-testid="wizard-metric-alarms"
                    />
                    <span>vCenter alarms and events</span>
                  </label>
                  <p class="cr-field-desc">
                    Triggered alarms and bounded, credential-screened recent events.
                  </p>
                </div>
              </div>
            </fieldset>

            <FormField
              v-slot="field"
              label="Polling interval (seconds)"
              required
              :help="`Collector interval between ${MIN_POLL_INTERVAL_SECONDS} and ${MAX_POLL_INTERVAL_SECONDS} seconds (prefilled from Settings default: ${defaultPollSeconds} s).`"
              :error="pollingIntervalIssue?.message ?? ''"
              :code="pollingIntervalIssue?.code ?? ''"
            >
              <input
                :id="field.id"
                :value="pollingIntervalInput"
                type="number"
                class="cr-input"
                :class="{ invalid: field.invalid }"
                :min="MIN_POLL_INTERVAL_SECONDS"
                :max="MAX_POLL_INTERVAL_SECONDS"
                step="1"
                :aria-describedby="field.describedby"
                :aria-invalid="field.invalid || undefined"
                data-testid="wizard-poll-interval"
                @input="onPollingIntervalInput"
              />
            </FormField>

            <FormField
              v-slot="field"
              label="Visibility"
              required
              help="Host, cluster, datastore, and unmanaged-VM figures are always restricted to platform administrators. Sharing allows named organisation tenants to view only their own provisioned VMs."
            >
              <select
                :id="field.id"
                v-model="visibility"
                class="cr-select"
                :aria-describedby="field.describedby"
                data-testid="wizard-visibility"
                @change="visibilityTouched = true"
              >
                <option value="platform_admins">Platform administrators only</option>
                <option value="shared">Shared with named tenants</option>
              </select>
            </FormField>

            <FormField
              v-if="visibility === 'shared'"
              v-slot="field"
              label="Shared tenants"
              required
              help="Type an organisation tenant identifier (for example acme) and press Enter."
              :error="(visibilityTouched || sharedTenants.length === 0) ? (visibilityIssue?.message ?? '') : ''"
              :code="(visibilityTouched || sharedTenants.length === 0) ? (visibilityIssue?.code ?? '') : ''"
            >
              <TagInput
                v-model="sharedTenants"
                :suggestions="knownTenants"
                label="Shared tenants"
                :input-id="field.id"
                placeholder="Add tenant and press Enter…"
              />
            </FormField>

            <section
              class="cr-virt-summary-card"
              aria-label="Registration summary"
              data-testid="wizard-step3-summary"
            >
              <h3>Summary</h3>
              <dl class="cr-virt-summary-grid">
                <div>
                  <dt>Platform name</dt>
                  <dd>{{ platformName.trim() }}</dd>
                </div>
                <div>
                  <dt>Platform type</dt>
                  <dd>{{ selectedType?.name ?? '—' }}</dd>
                </div>
                <div>
                  <dt>Endpoint</dt>
                  <dd><code class="cr-virt-mono">{{ endpoint.trim() }}</code></dd>
                </div>
                <div>
                  <dt>TLS verification</dt>
                  <dd>{{ tlsVerify ? (caRef.trim() ? `Enabled (${caRef.trim()})` : 'Enabled') : 'Disabled' }}</dd>
                </div>
                <div>
                  <dt>Credential reference</dt>
                  <dd><code class="cr-virt-mono">{{ effectiveCredentialRef }}</code></dd>
                </div>
                <div>
                  <dt>Polling interval</dt>
                  <dd>{{ pollingIntervalInput.trim() }} s</dd>
                </div>
              </dl>
            </section>
          </div>
        </template>
      </WizardStepper>
    </div>

    <!-- Finish confirmation modal naming exact endpoint with A4.3 read-only guarantee -->
    <ModalDialog
      :open="confirmFinishOpen"
      title="Confirm read-only vCenter registration"
      test-id="wizard-finish-confirm-modal"
      :close-on-backdrop="!submitting"
      @close="!submitting && (confirmFinishOpen = false)"
    >
      <div class="cr-virt-confirm-body">
        <p class="cr-virt-readonly-quote" data-testid="wizard-readonly-statement">
          The platform will read from this vCenter. It never changes it.
        </p>

        <dl class="cr-virt-summary-grid">
          <div>
            <dt>Name</dt>
            <dd>{{ platformName.trim() }}</dd>
          </div>
          <div>
            <dt>Endpoint</dt>
            <dd>
              <code class="cr-virt-mono" data-testid="wizard-confirm-endpoint">{{
                endpoint.trim()
              }}</code>
            </dd>
          </div>
          <div>
            <dt>Credential reference</dt>
            <dd><code class="cr-virt-mono">{{ effectiveCredentialRef }}</code></dd>
          </div>
          <div>
            <dt>Polling interval</dt>
            <dd>{{ pollingIntervalInput.trim() }} s</dd>
          </div>
          <div>
            <dt>Visibility</dt>
            <dd>
              {{
                visibility === 'shared'
                  ? `Shared with: ${sharedTenants.join(', ')}`
                  : 'Platform administrators only'
              }}
            </dd>
          </div>
        </dl>

        <ErrorBanner
          v-if="submitError"
          :message="submitError.message"
          :code="submitError.code"
        />
      </div>

      <template #footer>
        <button
          type="button"
          class="cr-btn"
          :disabled="submitting"
          data-testid="wizard-finish-cancel"
          @click="confirmFinishOpen = false"
        >
          Cancel
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-primary"
          :disabled="submitting"
          data-testid="wizard-finish-accept"
          @click="confirmAndCreatePlatform"
        >
          {{ submitting ? 'Registering & polling…' : 'Confirm & run first poll' }}
        </button>
      </template>
    </ModalDialog>

    <!-- First-poll discovery summary modal -->
    <ModalDialog
      :open="discoveryOpen"
      title="First poll completed"
      test-id="wizard-discovery-modal"
      @close="closeDiscoveryAndReturn"
    >
      <div v-if="discoveryPoll" class="cr-virt-discovery-body" data-testid="wizard-discovery-summary">
        <div class="cr-virt-discovery-head">
          <div>
            <strong>{{ discoveryPoll.platform.name }}</strong>
            <div class="cr-field-desc">
              <code class="cr-virt-mono">{{ discoveryPoll.platform.endpoint }}</code>
              <span> · {{ discoveryPoll.duration_ms }} ms</span>
            </div>
          </div>
          <div style="display: flex; align-items: center; gap: 6px">
            <span
              v-if="discoveryPoll.platform.simulated"
              class="cr-status-badge cr-tone-info"
              data-testid="wizard-discovery-simulated"
            >
              Simulated
            </span>
            <StatusBadge
              :status="discoveryPoll.platform.status"
              :tone="platformStatusTone(discoveryPoll.platform.status)"
              :label="platformStatusLabel(discoveryPoll.platform.status)"
            />
          </div>
        </div>

        <div class="cr-virt-discovery-stats">
          <div class="cr-virt-stat-box">
            <span class="cr-virt-stat-label">Clusters</span>
            <strong class="cr-virt-stat-num" data-testid="wizard-discovered-clusters">{{
              discoveryPoll.cluster_count
            }}</strong>
          </div>
          <div class="cr-virt-stat-box">
            <span class="cr-virt-stat-label">ESXi hosts</span>
            <strong class="cr-virt-stat-num" data-testid="wizard-discovered-hosts">{{
              discoveryPoll.host_count
            }}</strong>
          </div>
          <div class="cr-virt-stat-box">
            <span class="cr-virt-stat-label">Datastores</span>
            <strong class="cr-virt-stat-num" data-testid="wizard-discovered-datastores">{{
              discoveryPoll.datastore_count
            }}</strong>
          </div>
          <div class="cr-virt-stat-box">
            <span class="cr-virt-stat-label">VMs</span>
            <strong class="cr-virt-stat-num" data-testid="wizard-discovered-vms">{{
              discoveryPoll.vm_count
            }}</strong>
          </div>
        </div>
      </div>

      <template #footer>
        <button
          type="button"
          class="cr-btn cr-btn-primary"
          data-testid="wizard-discovery-done"
          @click="closeDiscoveryAndReturn"
        >
          View virtualization platforms
        </button>
      </template>
    </ModalDialog>
  </div>
</template>

<style scoped>
.cr-virt-wizard-card {
  max-width: 860px;
}
.cr-virt-type-fieldset {
  border: 0;
  margin: 0;
  padding: 0;
}
.cr-virt-section-legend {
  font-size: 14px;
  font-weight: 650;
  color: var(--cr-ink);
  margin-bottom: 4px;
}
.cr-virt-type-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(290px, 1fr));
  gap: 12px;
}
.cr-virt-type-tile {
  display: flex;
  align-items: flex-start;
  gap: 14px;
  padding: 16px;
  border-radius: var(--cr-radius);
  border: 1.5px solid var(--cr-border-strong);
  background: var(--cr-surface);
  color: var(--cr-ink);
  cursor: pointer;
}
.cr-virt-type-tile:hover {
  background: var(--cr-surface-hover);
}
.cr-virt-type-tile.is-selected {
  border-color: var(--cr-primary);
  background: var(--cr-surface-subtle);
  box-shadow: 0 0 0 1px var(--cr-primary);
}
.cr-virt-type-tile:focus-within {
  outline: 2px solid var(--cr-focus-ring);
  outline-offset: 2px;
}
.cr-virt-type-icon {
  width: 40px;
  height: 40px;
  border-radius: 10px;
  background: var(--cr-info-bg);
  color: var(--cr-info-ink);
  display: grid;
  place-items: center;
  flex-shrink: 0;
}
.cr-virt-type-content {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  flex: 1;
}
.cr-virt-type-title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.cr-virt-type-name {
  font-size: 14.5px;
  color: var(--cr-ink);
}
.cr-virt-type-desc {
  font-size: 13px;
  color: var(--cr-ink-secondary);
  line-height: 1.45;
}
.cr-virt-step-form {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.cr-virt-tls-row {
  display: grid;
  grid-template-columns: minmax(220px, 1fr) minmax(260px, 1.3fr);
  gap: 16px;
  align-items: start;
  margin-bottom: 4px;
}
@media (max-width: 720px) {
  .cr-virt-tls-row {
    grid-template-columns: 1fr;
  }
}
.cr-virt-tls-check {
  padding-top: 6px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.cr-virt-cred-fieldset {
  margin-top: 6px;
}
.cr-virt-ref-status-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  margin-bottom: 14px;
  border-radius: var(--cr-radius-sm);
  border: 1px solid var(--cr-border);
  background: var(--cr-surface);
}
.cr-virt-ref-vars {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.cr-virt-ref-vars-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--cr-ink-secondary);
}
.cr-virt-ref-var-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.cr-virt-mono {
  font-family: var(--cr-mono);
  font-size: 12px;
  padding: 2px 6px;
  border-radius: 4px;
  background: var(--cr-neutral-bg);
  color: var(--cr-neutral-ink);
}
.cr-virt-ref-resolution {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.cr-virt-ref-detail {
  font-size: 12.5px;
  color: var(--cr-ink-secondary);
}
.cr-virt-probe-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  margin-top: 4px;
}
.cr-virt-probe-ok {
  background: var(--cr-success-bg);
  color: var(--cr-success-ink);
  border-color: var(--cr-success-border);
  align-items: center;
}
.cr-virt-probe-sub {
  margin-left: 6px;
  font-size: 12px;
}
.cr-virt-probe-fail-body {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.cr-virt-metrics-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-bottom: 8px;
}
.cr-virt-metric-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.cr-virt-summary-card {
  margin-top: 8px;
  padding: 14px 16px;
  border-radius: var(--cr-radius);
  border: 1px solid var(--cr-border);
  background: var(--cr-surface-subtle);
}
.cr-virt-summary-card h3 {
  margin: 0 0 10px;
  font-size: 13.5px;
  font-weight: 700;
  color: var(--cr-ink);
}
.cr-virt-summary-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px 16px;
  margin: 0;
}
@media (max-width: 600px) {
  .cr-virt-summary-grid {
    grid-template-columns: 1fr;
  }
}
.cr-virt-summary-grid dt {
  font-size: 11.5px;
  font-weight: 650;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--cr-ink-muted);
}
.cr-virt-summary-grid dd {
  margin: 2px 0 0;
  font-size: 13.5px;
  color: var(--cr-ink);
  word-break: break-word;
}
.cr-virt-confirm-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.cr-virt-readonly-quote {
  margin: 0;
  padding: 12px 14px;
  border-radius: var(--cr-radius-sm);
  border: 1px solid var(--cr-info-border);
  background: var(--cr-info-bg);
  color: var(--cr-info-ink);
  font-weight: 650;
  font-size: 13.5px;
}
.cr-virt-discovery-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.cr-virt-discovery-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.cr-virt-discovery-stats {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}
@media (max-width: 560px) {
  .cr-virt-discovery-stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
.cr-virt-stat-box {
  padding: 12px;
  border-radius: var(--cr-radius-sm);
  border: 1px solid var(--cr-border);
  background: var(--cr-surface-subtle);
  display: flex;
  flex-direction: column;
  gap: 4px;
  text-align: center;
}
.cr-virt-stat-label {
  font-size: 12px;
  color: var(--cr-ink-secondary);
}
.cr-virt-stat-num {
  font-size: 20px;
  font-weight: 700;
  color: var(--cr-ink);
}
</style>
