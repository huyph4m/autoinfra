<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { ApiError, ErrorBanner, SlideDrawer, StatusBadge } from '../../../shell'
import { scenariosApi } from '../api'
import type {
  AiCapability,
  AiCustomizationPlanView,
  AiProviderMode,
  CustomNodeDetailView,
  GuestOsFamily,
  OsCustomizationMode,
  ScriptInterpreter,
  ScriptValidationResultView,
  VerifyCheckSpec,
} from '../types'

const props = defineProps<{
  open: boolean
}>()

const emit = defineEmits<{
  close: []
  created: [record: CustomNodeDetailView]
}>()

const uid = useId()
const displayNameId = `cr-cn-name-${uid}`
const defIdInputId = `cr-cn-id-${uid}`
const versionId = `cr-cn-ver-${uid}`
const categoryId = `cr-cn-cat-${uid}`
const kindId = `cr-cn-kind-${uid}`
const osFamilyId = `cr-cn-os-${uid}`
const baseImageId = `cr-cn-img-${uid}`
const vcpuId = `cr-cn-vcpu-${uid}`
const ramId = `cr-cn-ram-${uid}`
const diskId = `cr-cn-disk-${uid}`
const descId = `cr-cn-desc-${uid}`
const visId = `cr-cn-vis-${uid}`
const interpId = `cr-cn-interp-${uid}`
const runAsId = `cr-cn-runas-${uid}`
const workDirId = `cr-cn-workdir-${uid}`
const timeoutId = `cr-cn-timeout-${uid}`
const scriptId = `cr-cn-script-${uid}`
const aiInstrId = `cr-cn-ai-instr-${uid}`
const aiIterId = `cr-cn-ai-iter-${uid}`
const aiProvId = `cr-cn-ai-prov-${uid}`

const ALL_CAPABILITIES: Array<{ id: AiCapability; label: string }> = [
  { id: 'packages', label: 'Packages & Features' },
  { id: 'services', label: 'Services' },
  { id: 'users', label: 'Local Users' },
  { id: 'files', label: 'Config Files' },
  { id: 'firewall', label: 'Host Firewall' },
  { id: 'hardening', label: 'OS Hardening' },
  { id: 'observability', label: 'Audit & Logging' },
  { id: 'web_app', label: 'Web / Health App' },
  { id: 'containers', label: 'Containers' },
  { id: 'networking', label: 'Networking' },
]

const SAMPLE_LINUX_SCRIPT = `# --- Install web stack
apt-get update -qq
apt-get install -y --no-install-recommends nginx fail2ban
# --- Enable services and configure firewall
systemctl enable --now nginx
ufw allow 8080/tcp`

const SAMPLE_WINDOWS_SCRIPT = `# --- Install IIS and harden firewall
Install-WindowsFeature -Name Web-Server -IncludeManagementTools
Start-Service -Name 'W3SVC'
New-NetFirewallRule -DisplayName 'Allow-8080' -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow`

const SAMPLE_LINUX_INSTRUCTION =
  'Install nginx and fail2ban, harden SSH to key-only authentication, create analyst user named soc_analyst, expose a health endpoint on port 8080, and enable auditd logging.'

const SAMPLE_WINDOWS_INSTRUCTION =
  'Install IIS web server, create local user named lab_analyst, enable Windows Firewall allowing port 443 and 8080, and apply Windows hardening baseline.'

const displayName = ref('')
const definitionId = ref('')
const idTouched = ref(false)
const version = ref('1.0.0')
const category = ref('compute')
const kind = ref('vm')
const osFamily = ref<GuestOsFamily>('linux')
const baseImage = ref('ubuntu-22.04-lts')
const vcpu = ref(2)
const memoryMb = ref(2048)
const storageGb = ref(20)
const description = ref('')
const visibility = ref<'tenant' | 'private' | 'shared'>('tenant')
const submitForReview = ref(true)

// OS Customization mode
const customizationMode = ref<OsCustomizationMode>('pre_script')

// Option 1: Pre-Script state
const interpreter = ref<ScriptInterpreter>('bash')
const preScript = ref(SAMPLE_LINUX_SCRIPT)
const runAs = ref('root')
const workingDir = ref('/tmp')
const scriptTimeout = ref(300)
const verifyChecks = ref<VerifyCheckSpec[]>([
  { kind: 'service_active', target: 'nginx', description: 'Nginx service is running' },
])
const scriptValidation = ref<ScriptValidationResultView | null>(null)
const validateBusy = ref(false)

// Option 2: AI Agent state
const aiInstruction = ref(SAMPLE_LINUX_INSTRUCTION)
const allowedCapabilities = ref<AiCapability[]>([
  'packages',
  'services',
  'users',
  'files',
  'firewall',
  'hardening',
  'observability',
  'web_app',
])
const aiMaxIterations = ref(5)
const aiProviderMode = ref<AiProviderMode>('deterministic')
const aiPlanPreview = ref<AiCustomizationPlanView | null>(null)
const aiPlanBusy = ref(false)

const submitBusy = ref(false)
const formError = ref<ApiError | { code: string; message: string } | null>(null)

function slugifyId(raw: string): string {
  const cleaned = raw
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '-')
    .replace(/^[^a-z]+/, '')
    .replace(/-+/g, '-')
    .replace(/[-_]+$/, '')
    .slice(0, 62)
  return cleaned
}

watch(displayName, (val) => {
  if (!idTouched.value) {
    definitionId.value = slugifyId(val)
  }
})

watch(osFamily, (nextOs) => {
  scriptValidation.value = null
  aiPlanPreview.value = null
  if (nextOs === 'windows') {
    if (baseImage.value === 'ubuntu-22.04-lts') baseImage.value = 'windows-server-2022'
    interpreter.value = 'powershell'
    if (runAs.value === 'root') runAs.value = 'Administrator'
    if (workingDir.value === '/tmp') workingDir.value = 'C:\\Temp'
    if (preScript.value === SAMPLE_LINUX_SCRIPT) preScript.value = SAMPLE_WINDOWS_SCRIPT
    if (aiInstruction.value === SAMPLE_LINUX_INSTRUCTION) {
      aiInstruction.value = SAMPLE_WINDOWS_INSTRUCTION
    }
  } else {
    if (baseImage.value === 'windows-server-2022') baseImage.value = 'ubuntu-22.04-lts'
    if (interpreter.value === 'powershell') interpreter.value = 'bash'
    if (runAs.value === 'Administrator') runAs.value = 'root'
    if (workingDir.value === 'C:\\Temp') workingDir.value = '/tmp'
    if (preScript.value === SAMPLE_WINDOWS_SCRIPT) preScript.value = SAMPLE_LINUX_SCRIPT
    if (aiInstruction.value === SAMPLE_WINDOWS_INSTRUCTION) {
      aiInstruction.value = SAMPLE_LINUX_INSTRUCTION
    }
  }
})

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      formError.value = null
      scriptValidation.value = null
      aiPlanPreview.value = null
    }
  },
)

const availableInterpreters = computed<Array<{ value: ScriptInterpreter; label: string }>>(() => {
  if (osFamily.value === 'windows') {
    return [{ value: 'powershell', label: 'PowerShell (Windows Guest)' }]
  }
  return [
    { value: 'bash', label: 'Bash (/bin/bash)' },
    { value: 'sh', label: 'POSIX sh (/bin/sh)' },
    { value: 'cloud_init', label: 'cloud-init (#cloud-config YAML)' },
    { value: 'powershell', label: 'PowerShell (pwsh)' },
  ]
})

function toggleCapability(cap: AiCapability) {
  if (allowedCapabilities.value.includes(cap)) {
    allowedCapabilities.value = allowedCapabilities.value.filter((c) => c !== cap)
  } else {
    allowedCapabilities.value = [...allowedCapabilities.value, cap]
  }
  aiPlanPreview.value = null
}

function addVerifyCheck() {
  verifyChecks.value = [
    ...verifyChecks.value,
    { kind: 'service_active', target: '', description: '' },
  ]
}

function removeVerifyCheck(index: number) {
  verifyChecks.value = verifyChecks.value.filter((_, idx) => idx !== index)
}

async function onValidateScript() {
  formError.value = null
  validateBusy.value = true
  try {
    scriptValidation.value = await scenariosApi.validatePreScript({
      os_family: osFamily.value,
      interpreter: interpreter.value,
      script: preScript.value,
    })
  } catch (err) {
    if (err instanceof ApiError) formError.value = err
    else if (err instanceof Error) formError.value = { code: 'validate_failed', message: err.message }
  } finally {
    validateBusy.value = false
  }
}

async function onPreviewAiPlan() {
  formError.value = null
  if (allowedCapabilities.value.length === 0) {
    formError.value = {
      code: 'empty_capabilities',
      message: 'Select at least one allowed OS capability for the AI Agent.',
    }
    return
  }
  aiPlanBusy.value = true
  try {
    aiPlanPreview.value = await scenariosApi.previewAiPlan({
      os_family: osFamily.value,
      instruction: aiInstruction.value,
      allowed_capabilities: allowedCapabilities.value,
      max_iterations: aiMaxIterations.value,
      provider_mode: aiProviderMode.value,
    })
  } catch (err) {
    aiPlanPreview.value = null
    if (err instanceof ApiError) formError.value = err
    else if (err instanceof Error) formError.value = { code: 'ai_plan_failed', message: err.message }
  } finally {
    aiPlanBusy.value = false
  }
}

const canSubmit = computed(() => {
  if (submitBusy.value) return false
  if (displayName.value.trim().length < 2 || definitionId.value.trim().length < 2) return false
  if (customizationMode.value === 'pre_script' && preScript.value.trim().length === 0) return false
  if (
    customizationMode.value === 'ai_agent' &&
    (aiInstruction.value.trim().length < 10 || allowedCapabilities.value.length === 0)
  ) {
    return false
  }
  return true
})

async function onSubmit() {
  formError.value = null
  submitBusy.value = true
  try {
    const cleanChecks = verifyChecks.value.filter((c) => c.target.trim().length > 0)
    const created = await scenariosApi.createCustomNode({
      definition_id: definitionId.value.trim(),
      version: version.value.trim() || '1.0.0',
      display_name: displayName.value.trim(),
      category: category.value,
      kind: kind.value,
      description:
        description.value.trim() ||
        `Custom ${osFamily.value} node with ${customizationMode.value.replace('_', ' ')} OS customization.`,
      base_image: baseImage.value.trim() || 'ubuntu-22.04-lts',
      os_family: osFamily.value,
      vcpu: Number(vcpu.value) || 2,
      memory_mb: Number(memoryMb.value) || 2048,
      storage_gb: Number(storageGb.value) || 20,
      visibility: visibility.value,
      customization_mode: customizationMode.value,
      pre_script:
        customizationMode.value === 'pre_script'
          ? {
              interpreter: interpreter.value,
              script: preScript.value,
              timeout_seconds: Number(scriptTimeout.value) || 300,
              run_as: runAs.value.trim() || null,
              working_dir: workingDir.value.trim() || null,
              verify_checks: cleanChecks,
            }
          : null,
      ai_agent:
        customizationMode.value === 'ai_agent'
          ? {
              instruction: aiInstruction.value.trim(),
              allowed_capabilities: allowedCapabilities.value,
              max_iterations: Number(aiMaxIterations.value) || 5,
              provider_mode: aiProviderMode.value,
              approved_plan: aiPlanPreview.value,
            }
          : null,
      submit_for_review: submitForReview.value,
    })
    displayName.value = ''
    definitionId.value = ''
    idTouched.value = false
    description.value = ''
    scriptValidation.value = null
    aiPlanPreview.value = null
    emit('created', created)
  } catch (err) {
    if (err instanceof ApiError) formError.value = err
    else if (err instanceof Error) formError.value = { code: 'create_failed', message: err.message }
  } finally {
    submitBusy.value = false
  }
}
</script>

<template>
  <SlideDrawer
    :open="open"
    title="Create Custom Node"
    subtitle="Define a reusable node template with post-creation in-OS customization (Pre-Script or AI Agent)"
    test-id="custom-node-creator-drawer"
    @close="emit('close')"
  >
    <div style="display: flex; flex-direction: column; gap: 16px">
      <ErrorBanner
        v-if="formError"
        :error="formError"
        dismissible
        @dismiss="formError = null"
      />

      <!-- Section 1: Node Identity & VM Baseline -->
      <section class="cr-card" style="padding: 14px">
        <h3 class="cr-cn-section-title">1. Node Template &amp; VM Baseline</h3>
        <div class="cr-cn-grid-2">
          <div class="cr-field">
            <label class="cr-field-label" :for="displayNameId">
              Display name <span class="cr-required-star" aria-hidden="true">*</span>
            </label>
            <input
              :id="displayNameId"
              v-model="displayName"
              type="text"
              class="cr-input"
              placeholder="Hardened Web Sensor VM"
              maxlength="120"
              data-testid="cn-display-name"
            />
          </div>
          <div class="cr-field">
            <label class="cr-field-label" :for="defIdInputId">
              Node definition ID <span class="cr-required-star" aria-hidden="true">*</span>
            </label>
            <input
              :id="defIdInputId"
              v-model="definitionId"
              type="text"
              class="cr-input"
              placeholder="hardened-web-sensor"
              maxlength="63"
              data-testid="cn-definition-id"
              @input="idTouched = true"
            />
          </div>
          <div class="cr-field">
            <label class="cr-field-label" :for="osFamilyId">Guest OS family</label>
            <select
              :id="osFamilyId"
              v-model="osFamily"
              class="cr-select"
              data-testid="cn-os-family"
            >
              <option value="linux">Linux</option>
              <option value="windows">Windows</option>
            </select>
          </div>
          <div class="cr-field">
            <label class="cr-field-label" :for="baseImageId">Base VM image / template</label>
            <input
              :id="baseImageId"
              v-model="baseImage"
              type="text"
              class="cr-input"
              maxlength="120"
              data-testid="cn-base-image"
            />
          </div>
          <div class="cr-field">
            <label class="cr-field-label" :for="categoryId">Category</label>
            <select :id="categoryId" v-model="category" class="cr-select" data-testid="cn-category">
              <option value="compute">Compute</option>
              <option value="security">Security</option>
              <option value="endpoints">Endpoints</option>
              <option value="network">Network</option>
              <option value="custom">Custom</option>
            </select>
          </div>
          <div class="cr-field">
            <label class="cr-field-label" :for="kindId">Node kind</label>
            <select :id="kindId" v-model="kind" class="cr-select" data-testid="cn-kind">
              <option value="vm">Virtual Machine (vm)</option>
              <option value="endpoint">Workstation / Endpoint</option>
              <option value="security_appliance">Security Appliance</option>
              <option value="sensor">Telemetry Sensor</option>
              <option value="router">Router</option>
            </select>
          </div>
        </div>

        <div class="cr-cn-grid-3">
          <div class="cr-field">
            <label class="cr-field-label" :for="vcpuId">vCPU</label>
            <input :id="vcpuId" v-model.number="vcpu" type="number" min="1" max="64" class="cr-input" />
          </div>
          <div class="cr-field">
            <label class="cr-field-label" :for="ramId">RAM (MB)</label>
            <input
              :id="ramId"
              v-model.number="memoryMb"
              type="number"
              min="256"
              max="262144"
              step="256"
              class="cr-input"
            />
          </div>
          <div class="cr-field">
            <label class="cr-field-label" :for="diskId">Disk (GB)</label>
            <input
              :id="diskId"
              v-model.number="storageGb"
              type="number"
              min="1"
              max="4096"
              class="cr-input"
            />
          </div>
        </div>

        <div class="cr-cn-grid-2">
          <div class="cr-field">
            <label class="cr-field-label" :for="versionId">Version</label>
            <input :id="versionId" v-model="version" type="text" class="cr-input" maxlength="32" />
          </div>
          <div class="cr-field">
            <label class="cr-field-label" :for="visId">Visibility</label>
            <select :id="visId" v-model="visibility" class="cr-select">
              <option value="tenant">Tenant-wide</option>
              <option value="private">Private (author only)</option>
              <option value="shared">Shared</option>
            </select>
          </div>
        </div>

        <div class="cr-field" style="margin-bottom: 0">
          <label class="cr-field-label" :for="descId">Description</label>
          <textarea
            :id="descId"
            v-model="description"
            class="cr-textarea"
            rows="2"
            maxlength="1000"
            placeholder="Describe the purpose and OS role of this custom node…"
            data-testid="cn-description"
          />
        </div>
      </section>

      <!-- Section 2: In-OS Customization Mechanism Selector -->
      <section class="cr-card" style="padding: 14px">
        <h3 class="cr-cn-section-title">2. Inside-OS Customization (Runs When VM Is Created)</h3>
        <p class="cr-field-desc" style="margin: 0 0 12px">
          Choose how the platform customizes the guest OS during VM bootstrap (after power-on and
          before the baseline snapshot).
        </p>

        <div class="cr-cn-mode-grid" role="radiogroup" aria-label="OS customization mechanism">
          <button
            type="button"
            class="cr-cn-mode-card"
            :class="{ 'is-active': customizationMode === 'pre_script' }"
            role="radio"
            :aria-checked="customizationMode === 'pre_script'"
            data-testid="cn-mode-pre_script"
            @click="customizationMode = 'pre_script'"
          >
            <strong>Option 1: Pre-Script</strong>
            <span>Run a screened shell, PowerShell, or cloud-init script inside the guest OS.</span>
          </button>

          <button
            type="button"
            class="cr-cn-mode-card"
            :class="{ 'is-active': customizationMode === 'ai_agent' }"
            role="radio"
            :aria-checked="customizationMode === 'ai_agent'"
            data-testid="cn-mode-ai_agent"
            @click="customizationMode = 'ai_agent'"
          >
            <strong>Option 2: AI Agent</strong>
            <span>Describe desired OS setup in plain English; the AI Agent plans, applies &amp; verifies it.</span>
          </button>

          <button
            type="button"
            class="cr-cn-mode-card"
            :class="{ 'is-active': customizationMode === 'none' }"
            role="radio"
            :aria-checked="customizationMode === 'none'"
            data-testid="cn-mode-none"
            @click="customizationMode = 'none'"
          >
            <strong>None (Base Image)</strong>
            <span>Provision the base OS image/template as-is with no post-boot customization.</span>
          </button>
        </div>

        <!-- OPTION 1 PANEL: PRE-SCRIPT -->
        <div
          v-if="customizationMode === 'pre_script'"
          class="cr-cn-option-panel"
          data-testid="cn-prescript-panel"
        >
          <div class="cr-cn-grid-3">
            <div class="cr-field">
              <label class="cr-field-label" :for="interpId">Interpreter</label>
              <select
                :id="interpId"
                v-model="interpreter"
                class="cr-select"
                data-testid="cn-prescript-interpreter"
              >
                <option v-for="item in availableInterpreters" :key="item.value" :value="item.value">
                  {{ item.label }}
                </option>
              </select>
            </div>
            <div class="cr-field">
              <label class="cr-field-label" :for="runAsId">Run as user</label>
              <input :id="runAsId" v-model="runAs" type="text" class="cr-input" maxlength="64" />
            </div>
            <div class="cr-field">
              <label class="cr-field-label" :for="timeoutId">Timeout (sec)</label>
              <input
                :id="timeoutId"
                v-model.number="scriptTimeout"
                type="number"
                min="10"
                max="1800"
                class="cr-input"
              />
            </div>
          </div>

          <div class="cr-field">
            <label class="cr-field-label" :for="workDirId">Working directory</label>
            <input :id="workDirId" v-model="workingDir" type="text" class="cr-input" maxlength="220" />
          </div>

          <div class="cr-field">
            <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px">
              <label class="cr-field-label" :for="scriptId" style="margin-bottom: 0">
                Pre-script body <span class="cr-required-star" aria-hidden="true">*</span>
              </label>
              <button
                type="button"
                class="cr-btn cr-btn-sm"
                :disabled="validateBusy || !preScript.trim()"
                data-testid="cn-validate-script-btn"
                @click="onValidateScript"
              >
                {{ validateBusy ? 'Screening…' : 'Validate & Screen Script' }}
              </button>
            </div>
            <textarea
              :id="scriptId"
              v-model="preScript"
              class="cr-textarea cr-cn-code"
              rows="8"
              data-testid="cn-prescript-body"
              @input="scriptValidation = null"
            />
            <span class="cr-field-desc">
              Use <code># --- Stage Name</code> headers to split multi-step scripts. Hardcoded secrets and
              destructive/remote-pipe commands are rejected automatically.
            </span>
          </div>

          <!-- Live Script Screening Result -->
          <div
            v-if="scriptValidation"
            class="cr-banner"
            :class="scriptValidation.ok ? 'cr-banner-info' : 'cr-banner-danger'"
            data-testid="cn-script-validation-result"
          >
            <div style="display: flex; flex-direction: column; gap: 6px; width: 100%">
              <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px">
                <strong>
                  {{ scriptValidation.ok ? 'Safety screen passed' : 'Safety screen rejected script' }}
                </strong>
                <span style="font-family: var(--cr-mono); font-size: 11.5px">
                  {{ scriptValidation.line_count }} lines · {{ scriptValidation.byte_length }} B
                </span>
              </div>
              <ul v-if="scriptValidation.findings.length > 0" class="cr-cn-findings">
                <li v-for="(f, idx) in scriptValidation.findings" :key="idx">
                  <code>{{ f.code }}</code>
                  <span v-if="f.line"> (line {{ f.line }})</span>: {{ f.message }}
                </li>
              </ul>
            </div>
          </div>

          <!-- Post-script Verification Checks -->
          <div style="margin-top: 10px">
            <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 6px">
              <span class="cr-field-label" style="margin: 0">Post-Script Verification Checks</span>
              <button type="button" class="cr-btn cr-btn-sm" @click="addVerifyCheck">
                + Add Check
              </button>
            </div>
            <div v-for="(chk, idx) in verifyChecks" :key="idx" class="cr-cn-check-row">
              <select v-model="chk.kind" class="cr-select" aria-label="Verification check kind">
                <option value="service_active">Service active</option>
                <option value="port_listening">Port open/listening</option>
                <option value="package_installed">Package installed</option>
                <option value="file_exists">File exists</option>
                <option value="user_exists">User exists</option>
              </select>
              <input
                v-model="chk.target"
                type="text"
                class="cr-input"
                placeholder="Target (e.g. nginx, 8080, /etc/motd)"
                aria-label="Verification check target"
              />
              <button
                type="button"
                class="cr-btn cr-btn-sm"
                aria-label="Remove check"
                @click="removeVerifyCheck(idx)"
              >
                Remove
              </button>
            </div>
          </div>
        </div>

        <!-- OPTION 2 PANEL: AI AGENT -->
        <div
          v-else-if="customizationMode === 'ai_agent'"
          class="cr-cn-option-panel"
          data-testid="cn-ai-agent-panel"
        >
          <div class="cr-field">
            <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px">
              <label class="cr-field-label" :for="aiInstrId" style="margin-bottom: 0">
                User OS customization instruction <span class="cr-required-star" aria-hidden="true">*</span>
              </label>
              <button
                type="button"
                class="cr-btn cr-btn-sm cr-btn-primary"
                :disabled="aiPlanBusy || aiInstruction.trim().length < 10"
                data-testid="cn-generate-ai-plan-btn"
                @click="onPreviewAiPlan"
              >
                {{ aiPlanBusy ? 'Synthesizing Plan…' : 'Generate & Preview AI Plan' }}
              </button>
            </div>
            <textarea
              :id="aiInstrId"
              v-model="aiInstruction"
              class="cr-textarea"
              rows="4"
              maxlength="4000"
              placeholder="Describe what the AI Agent should install, configure, harden, and verify inside the VM OS…"
              data-testid="cn-ai-instruction"
              @input="aiPlanPreview = null"
            />
            <span class="cr-field-desc">
              The AI Agent translates your instruction into an auditable, safety-screened OS plan and runs a
              bounded <strong>observe → plan → apply → verify</strong> loop when the VM boots.
            </span>
          </div>

          <div class="cr-field">
            <span class="cr-field-label">Allowed OS Agent Capabilities (Fail-Closed Guardrails)</span>
            <div class="cr-cn-cap-grid">
              <label v-for="cap in ALL_CAPABILITIES" :key="cap.id" class="cr-cn-cap-chip">
                <input
                  type="checkbox"
                  :checked="allowedCapabilities.includes(cap.id)"
                  :data-testid="`cn-cap-${cap.id}`"
                  @change="toggleCapability(cap.id)"
                />
                <span>{{ cap.label }}</span>
              </label>
            </div>
          </div>

          <div class="cr-cn-grid-2">
            <div class="cr-field" style="margin-bottom: 0">
              <label class="cr-field-label" :for="aiProvId">AI Agent Engine</label>
              <select :id="aiProvId" v-model="aiProviderMode" class="cr-select" data-testid="cn-ai-provider">
                <option value="deterministic">Deterministic Built-in OS Agent (Offline)</option>
                <option value="live_llm">Live LLM Provider (Opt-in Required)</option>
              </select>
            </div>
            <div class="cr-field" style="margin-bottom: 0">
              <label class="cr-field-label" :for="aiIterId">Max Observe/Verify Iterations</label>
              <input
                :id="aiIterId"
                v-model.number="aiMaxIterations"
                type="number"
                min="1"
                max="10"
                class="cr-input"
              />
            </div>
          </div>

          <!-- Synthesized AI Plan Preview -->
          <div
            v-if="aiPlanPreview"
            class="cr-cn-plan-box"
            data-testid="cn-ai-plan-preview"
          >
            <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap">
              <strong>AI Agent Plan ({{ aiPlanPreview.steps.length }} steps)</strong>
              <code style="font-size: 11px">{{ aiPlanPreview.plan_digest.slice(0, 22) }}…</code>
            </div>
            <p class="cr-field-desc" style="margin: 4px 0 8px">{{ aiPlanPreview.summary }}</p>
            <div v-if="aiPlanPreview.warnings.length > 0" class="cr-banner cr-banner-warning" style="margin-bottom: 8px">
              <ul class="cr-cn-findings">
                <li v-for="(w, idx) in aiPlanPreview.warnings" :key="idx">{{ w }}</li>
              </ul>
            </div>
            <ol class="cr-cn-plan-steps">
              <li
                v-for="step in aiPlanPreview.steps"
                :key="step.step_id"
                class="cr-cn-plan-step"
                :data-testid="`cn-ai-step-${step.step_id}`"
              >
                <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap">
                  <strong>{{ step.order }}. {{ step.title }}</strong>
                  <div style="display: flex; gap: 6px">
                    <StatusBadge status="info" :label="step.capability" :dot="false" />
                    <StatusBadge
                      :status="step.risk_level === 'high' ? 'failed' : step.risk_level === 'medium' ? 'warning' : 'approved'"
                      :label="`risk: ${step.risk_level}`"
                      :dot="false"
                    />
                  </div>
                </div>
                <div style="font-size: 12px; color: var(--cr-ink-secondary)">{{ step.rationale }}</div>
                <pre class="cr-cn-step-code">{{ step.action_script }}</pre>
                <div style="font-size: 11.5px; color: var(--cr-ink-muted)">
                  Verify: <code>{{ step.verify_check.kind }}({{ step.verify_check.target }})</code>
                </div>
              </li>
            </ol>
          </div>
        </div>
      </section>

      <!-- Submit for review toggle -->
      <label class="cr-cn-checkbox-row">
        <input v-model="submitForReview" type="checkbox" data-testid="cn-submit-review-toggle" />
        <span>
          Submit immediately for security review (approval by a second reviewer unlocks use in Designer
          and VM provisioning).
        </span>
      </label>
    </div>

    <template #footer>
      <button type="button" class="cr-btn" @click="emit('close')">Cancel</button>
      <button
        type="button"
        class="cr-btn cr-btn-primary"
        :disabled="!canSubmit"
        data-testid="cn-create-submit-btn"
        @click="onSubmit"
      >
        {{ submitBusy ? 'Creating Custom Node…' : 'Create Custom Node' }}
      </button>
    </template>
  </SlideDrawer>
</template>

<style scoped>
.cr-cn-section-title {
  margin: 0 0 10px;
  font-size: 13.5px;
  font-weight: 700;
  color: var(--cr-ink);
}
.cr-cn-grid-2 {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.cr-cn-grid-3 {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}
.cr-cn-mode-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}
.cr-cn-mode-card {
  text-align: left;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1.5px solid var(--cr-border);
  background: var(--cr-surface-subtle);
  color: var(--cr-ink);
  display: flex;
  flex-direction: column;
  gap: 4px;
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}
.cr-cn-mode-card strong {
  font-size: 12.5px;
}
.cr-cn-mode-card span {
  font-size: 11.5px;
  color: var(--cr-ink-secondary);
  line-height: 1.4;
}
.cr-cn-mode-card.is-active {
  border-color: var(--cr-accent);
  background: var(--cr-accent-soft);
}
.cr-cn-option-panel {
  border-top: 1px solid var(--cr-border);
  padding-top: 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.cr-cn-code {
  font-family: var(--cr-mono);
  font-size: 12px;
  line-height: 1.5;
}
.cr-cn-findings {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
}
.cr-cn-check-row {
  display: grid;
  grid-template-columns: 165px 1fr auto;
  gap: 8px;
  margin-bottom: 6px;
}
.cr-cn-cap-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px;
}
.cr-cn-cap-chip {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  padding: 6px 8px;
  border-radius: 8px;
  border: 1px solid var(--cr-border);
  background: var(--cr-surface-subtle);
  cursor: pointer;
}
.cr-cn-plan-box {
  margin-top: 6px;
  padding: 12px;
  border-radius: 10px;
  border: 1px solid var(--cr-border);
  background: var(--cr-surface-subtle);
}
.cr-cn-plan-steps {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.cr-cn-plan-step {
  padding: 10px;
  border-radius: 8px;
  border: 1px solid var(--cr-border);
  background: var(--cr-surface);
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.cr-cn-step-code {
  margin: 0;
  padding: 8px 10px;
  border-radius: 6px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  font-family: var(--cr-mono);
  font-size: 11.5px;
  overflow-x: auto;
  white-space: pre-wrap;
}
.cr-cn-checkbox-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  font-size: 12.5px;
  color: var(--cr-ink-secondary);
  cursor: pointer;
}
@media (max-width: 720px) {
  .cr-cn-grid-2,
  .cr-cn-grid-3,
  .cr-cn-mode-grid,
  .cr-cn-cap-grid,
  .cr-cn-check-row {
    grid-template-columns: 1fr;
  }
}
</style>
