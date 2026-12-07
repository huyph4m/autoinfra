<script setup lang="ts">
import { computed, useId } from 'vue'
import { FormField, ShellIcon, StatusBadge, TagInput } from '../../../shell'
import type {
  BootstrapStatusView,
  SecretReferenceStatusView,
  SettingItemView,
} from '../types'
import {
  type TenantQuotaRowDraft,
  applyBadgeMeta,
  buildReadOnlyExplanation,
  formatSettingValue,
  humanizePropertyKey,
  sourceBadgeMeta,
} from '../validation'
import TenantQuotasEditor from './TenantQuotasEditor.vue'

const props = defineProps<{
  item: SettingItemView
  draft: unknown
  canManage: boolean
  errorMessage?: string
  errorCode?: string
  bootstrapStatus?: BootstrapStatusView | null
  secretReferences?: readonly SecretReferenceStatusView[]
  encryptedSecretStoreAvailable?: boolean
}>()

const emit = defineEmits<{
  'update:draft': [value: unknown]
  reset: [item: SettingItemView]
}>()

const uid = useId()
const labelId = `cr-srow-lbl-${uid}`
const descId = `cr-srow-desc-${uid}`
const errId = `cr-srow-err-${uid}`
const controlId = `cr-srow-ctrl-${uid}`

const isEditableControl = computed(
  () => props.canManage && props.item.can_edit && props.item.editable && props.item.apply !== 'deployment',
)

const sourceMeta = computed(() => sourceBadgeMeta(props.item.source))
const applyMeta = computed(() => applyBadgeMeta(props.item.apply))

const effectiveText = computed(() => formatSettingValue(props.item, props.item.effective_value))
const pendingText = computed(() =>
  props.item.pending_restart ? formatSettingValue(props.item, props.item.pending_value) : null,
)

const readOnlyNote = computed(() => buildReadOnlyExplanation(props.item, props.canManage))

const showWarning = computed(() => {
  if (!props.item.warning) return false
  if (props.item.key === 'job_executor') {
    return props.draft === 'inline' || props.item.effective_value === 'inline'
  }
  return true
})

const objectPropertyEntries = computed(() => {
  const propsMap = props.item.bounds.properties
  if (!propsMap) return []
  return Object.entries(propsMap)
})

const matchingSecretStatus = computed<SecretReferenceStatusView | null>(() => {
  if (!props.secretReferences || props.item.value_type !== 'secret_ref') return null
  const refStr = typeof props.item.effective_value === 'string' ? props.item.effective_value : ''
  if (!refStr) return null
  return props.secretReferences.find((r) => r.ref === refStr) ?? null
})

const describedByIds = computed(() => {
  const ids = [descId]
  if (props.errorMessage) ids.push(errId)
  return ids.join(' ')
})

function updateObjectField(subKey: string, val: string) {
  const cur =
    typeof props.draft === 'object' && props.draft !== null && !Array.isArray(props.draft)
      ? { ...(props.draft as Record<string, string>) }
      : {}
  cur[subKey] = val
  emit('update:draft', cur)
}

function objectFieldVal(subKey: string): string {
  if (typeof props.draft === 'object' && props.draft !== null && !Array.isArray(props.draft)) {
    return String((props.draft as Record<string, unknown>)[subKey] ?? '')
  }
  return ''
}
</script>

<template>
  <article
    class="cr-setting-row"
    :data-testid="`setting-row-${item.key}`"
    :data-setting-key="item.key"
  >
    <div class="cr-setting-main">
      <!-- Top header: Label + Badges + Reset -->
      <div class="cr-setting-header">
        <div class="cr-setting-title-wrap">
          <label
            v-if="
              item.value_type !== 'boolean' &&
              item.value_type !== 'object' &&
              item.value_type !== 'tenant_quotas' &&
              item.value_type !== 'status' &&
              !(item.value_type === 'list' && !isEditableControl)
            "
            :id="labelId"
            :for="controlId"
            class="cr-setting-label"
            :data-testid="`setting-label-${item.key}`"
          >
            {{ item.label }}
          </label>
          <span
            v-else
            :id="labelId"
            class="cr-setting-label"
            :data-testid="`setting-label-${item.key}`"
          >
            {{ item.label }}
          </span>
        </div>

        <div class="cr-setting-badges">
          <span :data-testid="`setting-source-${item.key}`">
            <StatusBadge
              :status="sourceMeta.status"
              :tone="sourceMeta.tone"
              :label="sourceMeta.label"
              :dot="false"
            />
          </span>
          <span :data-testid="`setting-apply-${item.key}`">
            <StatusBadge
              :status="applyMeta.status"
              :tone="applyMeta.tone"
              :label="applyMeta.label"
              :dot="true"
            />
          </span>
          <span
            v-if="item.secret_resolved !== null"
            :data-testid="`setting-secret-resolved-${item.key}`"
          >
            <StatusBadge
              :status="item.secret_resolved ? 'resolved' : 'unresolved'"
              :tone="item.secret_resolved ? 'success' : 'warning'"
              :label="item.secret_resolved ? 'Secret resolved' : 'Secret unresolved'"
              :dot="true"
            />
          </span>
          <button
            v-if="item.editable && item.apply !== 'deployment'"
            type="button"
            class="cr-btn cr-btn-sm"
            :disabled="!isEditableControl || !item.has_stored_value"
            :title="
              !isEditableControl
                ? 'Requires settings.manage permission'
                : item.has_stored_value
                  ? 'Reset stored override back to environment or default value'
                  : 'Using environment or default value'
            "
            :data-testid="`setting-reset-${item.key}`"
            @click="emit('reset', item)"
          >
            <ShellIcon name="refresh" :size="13" />
            <span>Reset</span>
          </button>
        </div>
      </div>

      <!-- Description + Allowed Bounds -->
      <p :id="descId" class="cr-setting-desc" :data-testid="`setting-description-${item.key}`">
        <span>{{ item.description }}</span>
        <span v-if="item.bounds.summary" class="cr-setting-bounds">
          Allowed: {{ item.bounds.summary }}.
        </span>
      </p>

      <!-- Environment variable(s) + effective / pending summary -->
      <div class="cr-setting-meta-line">
        <div class="cr-setting-vars" :data-testid="`setting-vars-${item.key}`">
          <template v-if="item.source_variables.length > 0">
            <code
              v-for="envVar in item.source_variables"
              :key="envVar"
              class="cr-setting-var-chip"
            >
              {{ envVar }}
            </code>
          </template>
          <code v-else class="cr-setting-var-chip">Launcher only ({{ item.key }})</code>
        </div>

        <div class="cr-setting-effective-wrap">
          <span class="cr-setting-effective" :data-testid="`setting-effective-${item.key}`">
            Effective: <code>{{ effectiveText }}</code>
          </span>
          <span
            v-if="pendingText !== null"
            class="cr-setting-pending"
            :data-testid="`setting-pending-${item.key}`"
          >
            Pending restart: <code>{{ pendingText }}</code>
          </span>
        </div>
      </div>

      <!-- Optional warning callout (e.g. inline executor, probe_seed simulation, retired identity) -->
      <div
        v-if="showWarning && item.warning"
        class="cr-setting-callout cr-setting-callout-warn"
        :data-testid="`setting-warning-${item.key}`"
      >
        <ShellIcon name="warning" :size="15" />
        <span>{{ item.warning }}</span>
      </div>

      <!-- Typed control area -->
      <div class="cr-setting-control-area">
        <!-- 1. Boolean toggle switch -->
        <div v-if="item.value_type === 'boolean'" class="cr-setting-switch-wrap">
          <button
            :id="controlId"
            type="button"
            role="switch"
            class="cr-setting-switch"
            :class="{ 'is-on': Boolean(draft) }"
            :aria-checked="Boolean(draft)"
            :aria-labelledby="labelId"
            :aria-describedby="describedByIds"
            :disabled="!isEditableControl"
            :data-testid="`setting-control-${item.key}`"
            @click="emit('update:draft', !draft)"
          >
            <span class="cr-setting-switch-track" aria-hidden="true">
              <span class="cr-setting-switch-thumb" />
            </span>
            <span class="cr-setting-switch-text" aria-hidden="true">
              {{ draft ? 'On' : 'Off' }}
            </span>
          </button>
        </div>

        <!-- 2. Integer / Number with optional unit -->
        <div
          v-else-if="item.value_type === 'integer' || item.value_type === 'number'"
          class="cr-setting-number-wrap"
        >
          <input
            :id="controlId"
            type="number"
            class="cr-input cr-setting-num-input"
            :class="{ invalid: Boolean(errorMessage) }"
            :step="item.value_type === 'integer' ? '1' : 'any'"
            :min="
              item.bounds.minimum !== null
                ? item.bounds.minimum
                : item.bounds.exclusive_minimum !== null
                  ? item.bounds.exclusive_minimum
                  : undefined
            "
            :max="item.bounds.maximum !== null ? item.bounds.maximum : undefined"
            :value="String(draft ?? '')"
            :disabled="!isEditableControl"
            :aria-describedby="describedByIds"
            :aria-invalid="Boolean(errorMessage)"
            :data-testid="`setting-control-${item.key}`"
            @input="emit('update:draft', ($event.target as HTMLInputElement).value)"
          />
          <span v-if="item.bounds.unit" class="cr-setting-unit-tag">
            {{ item.bounds.unit }}
          </span>
        </div>

        <!-- 3. Choice select -->
        <div v-else-if="item.value_type === 'choice'" class="cr-setting-text-wrap">
          <select
            :id="controlId"
            class="cr-select"
            :class="{ invalid: Boolean(errorMessage) }"
            :value="String(draft ?? '')"
            :disabled="!isEditableControl"
            :aria-describedby="describedByIds"
            :aria-invalid="Boolean(errorMessage)"
            :data-testid="`setting-control-${item.key}`"
            @change="emit('update:draft', ($event.target as HTMLSelectElement).value)"
          >
            <option v-for="opt in item.bounds.choices" :key="opt" :value="opt">
              {{ opt }}
            </option>
          </select>
        </div>

        <!-- 4. Path (nullable) -->
        <div v-else-if="item.value_type === 'path'" class="cr-setting-path-wrap">
          <input
            :id="controlId"
            type="text"
            class="cr-input cr-settings-mono-input"
            :class="{ invalid: Boolean(errorMessage) }"
            :value="typeof draft === 'string' ? draft : ''"
            placeholder="Default (unset)"
            :disabled="!isEditableControl"
            :aria-describedby="describedByIds"
            :aria-invalid="Boolean(errorMessage)"
            :data-testid="`setting-control-${item.key}`"
            @input="emit('update:draft', ($event.target as HTMLInputElement).value)"
          />
          <button
            v-if="isEditableControl && typeof draft === 'string' && draft.length > 0"
            type="button"
            class="cr-btn cr-btn-sm"
            :data-testid="`setting-clear-path-${item.key}`"
            @click="emit('update:draft', '')"
          >
            Use default
          </button>
        </div>

        <!-- 5. String / CIDR / Endpoint / Secret Reference -->
        <div
          v-else-if="
            item.value_type === 'string' ||
            item.value_type === 'cidr' ||
            item.value_type === 'endpoint' ||
            item.value_type === 'secret_ref'
          "
          class="cr-setting-secret-ref-col"
        >
          <input
            :id="controlId"
            type="text"
            class="cr-input cr-settings-mono-input"
            :class="{ invalid: Boolean(errorMessage) }"
            :value="typeof draft === 'string' ? draft : ''"
            :placeholder="
              item.value_type === 'secret_ref' ? 'secret://namespace/key' : undefined
            "
            :disabled="!isEditableControl"
            :aria-describedby="describedByIds"
            :aria-invalid="Boolean(errorMessage)"
            :data-testid="`setting-control-${item.key}`"
            @input="emit('update:draft', ($event.target as HTMLInputElement).value)"
          />
          <div
            v-if="matchingSecretStatus"
            class="cr-setting-secret-detail"
            :data-testid="`setting-secret-vars-${item.key}`"
          >
            <span v-for="ver in matchingSecretStatus.versions" :key="ver.version">
              Supplied via <code>{{ ver.password_variable }}</code> or mounted file under
              <code>{{ ver.file_dir_variable }}</code> ({{
                ver.resolved ? `resolved from ${ver.resolved_from}` : 'not resolved'
              }})
            </span>
          </div>
          <div
            v-if="item.key === 'secret_store_key_ref'"
            class="cr-setting-secret-detail"
            data-testid="credential-store-availability"
          >
            Encrypted credential store:
            <strong>
              {{
                encryptedSecretStoreAvailable
                  ? 'Available'
                  : 'Off (reference-only credential mode)'
              }}
            </strong>
          </div>
        </div>

        <!-- 6. List (editable TagInput or read-only structured list) -->
        <div v-else-if="item.value_type === 'list'" class="cr-setting-list-wrap">
          <TagInput
            v-if="isEditableControl"
            :input-id="controlId"
            :label="item.label"
            :model-value="Array.isArray(draft) ? (draft as string[]) : []"
            placeholder="Add item and press Enter"
            @update:model-value="emit('update:draft', $event)"
          />
          <div
            v-else
            class="cr-setting-readonly-box"
            :data-testid="`setting-control-${item.key}`"
          >
            <template
              v-if="Array.isArray(item.effective_value) && item.effective_value.length > 0"
            >
              <ul class="cr-setting-ro-list">
                <li v-for="(entry, idx) in item.effective_value" :key="idx">
                  <code>{{
                    typeof entry === 'object' && entry !== null
                      ? `${(entry as Record<string, unknown>).user}:${(entry as Record<string, unknown>).role}:${(entry as Record<string, unknown>).tenant}`
                      : String(entry)
                  }}</code>
                </li>
              </ul>
            </template>
            <span v-else>No entries configured.</span>
          </div>
        </div>

        <!-- 7. Structured Object -->
        <div v-else-if="item.value_type === 'object'" class="cr-setting-object-wrap">
          <fieldset
            v-if="objectPropertyEntries.length > 0"
            class="cr-fieldset cr-setting-object-fieldset"
            :disabled="!isEditableControl"
            :data-testid="`setting-control-${item.key}`"
          >
            <legend>{{ item.label }} parameters</legend>
            <div class="cr-setting-object-grid">
              <FormField
                v-for="[subKey, constraint] in objectPropertyEntries"
                :key="subKey"
                v-slot="{ id: subId }"
                :label="humanizePropertyKey(subKey)"
                :help="
                  [
                    constraint.minimum !== undefined ? `min ${constraint.minimum}` : '',
                    constraint.maximum !== undefined ? `max ${constraint.maximum}` : '',
                    constraint.unit ? `unit: ${constraint.unit}` : '',
                  ]
                    .filter(Boolean)
                    .join(' · ')
                "
              >
                <div class="cr-setting-number-wrap">
                  <input
                    :id="subId"
                    type="number"
                    step="1"
                    class="cr-input cr-setting-num-input"
                    :min="constraint.minimum"
                    :max="constraint.maximum"
                    :value="objectFieldVal(subKey)"
                    :disabled="!isEditableControl"
                    :data-testid="`setting-subcontrol-${item.key}-${subKey}`"
                    @input="
                      updateObjectField(subKey, ($event.target as HTMLInputElement).value)
                    "
                  />
                  <span v-if="constraint.unit" class="cr-setting-unit-tag">
                    {{ constraint.unit }}
                  </span>
                </div>
              </FormField>
            </div>
          </fieldset>

          <div
            v-else
            class="cr-setting-readonly-box"
            :data-testid="`setting-control-${item.key}`"
          >
            <code>{{ effectiveText }}</code>
          </div>
        </div>

        <!-- 8. Per-tenant quota grid -->
        <div v-else-if="item.value_type === 'tenant_quotas'" class="cr-setting-quotas-wrap">
          <TenantQuotasEditor
            :model-value="Array.isArray(draft) ? (draft as TenantQuotaRowDraft[]) : []"
            :disabled="!isEditableControl"
            @update:model-value="emit('update:draft', $event)"
          />
        </div>

        <!-- 9. Read-only Status entries (bootstrap_admin, secret_values) -->
        <div v-else-if="item.value_type === 'status'" class="cr-setting-status-wrap">
          <!-- Bootstrap administrator detail card -->
          <div
            v-if="item.key === 'bootstrap_admin' && bootstrapStatus"
            class="cr-setting-status-card"
            data-testid="bootstrap-admin-status"
          >
            <div class="cr-setting-kv-grid">
              <div>
                <span class="cr-setting-kv-label">Platform administrator exists</span>
                <div>
                  <StatusBadge
                    :status="bootstrapStatus.platform_admin_exists ? 'ready' : 'missing'"
                    :tone="bootstrapStatus.platform_admin_exists ? 'success' : 'warning'"
                    :label="bootstrapStatus.platform_admin_exists ? 'Yes' : 'No'"
                    :dot="true"
                  />
                </div>
              </div>
              <div>
                <span class="cr-setting-kv-label">Bootstrap login</span>
                <div><code>{{ bootstrapStatus.login ?? 'Not configured' }}</code></div>
              </div>
              <div>
                <span class="cr-setting-kv-label">Tenant</span>
                <div><code>{{ bootstrapStatus.tenant ?? '—' }}</code></div>
              </div>
              <div>
                <span class="cr-setting-kv-label">Password reference</span>
                <div><code>{{ bootstrapStatus.password_ref ?? '—' }}</code></div>
              </div>
              <div v-if="bootstrapStatus.password_variable">
                <span class="cr-setting-kv-label">Supplying environment variable</span>
                <div><code>{{ bootstrapStatus.password_variable }}</code></div>
              </div>
              <div v-if="bootstrapStatus.password_ref_resolved !== null">
                <span class="cr-setting-kv-label">Reference resolution</span>
                <div>
                  <StatusBadge
                    :status="bootstrapStatus.password_ref_resolved ? 'resolved' : 'unresolved'"
                    :tone="bootstrapStatus.password_ref_resolved ? 'success' : 'warning'"
                    :label="bootstrapStatus.password_ref_resolved ? 'Resolved' : 'Unresolved'"
                    :dot="true"
                  />
                </div>
              </div>
            </div>
          </div>

          <!-- Secret references resolution table (never displays values) -->
          <div
            v-else-if="item.key === 'secret_values' && secretReferences"
            class="cr-setting-status-card"
            data-testid="secret-references-status"
          >
            <p v-if="secretReferences.length === 0" class="cr-field-desc">
              No <code>secret://</code> references are currently registered.
            </p>
            <div v-else class="cr-table-scroll">
              <table class="cr-table">
                <caption>Resolution status of secret:// references in use</caption>
                <thead>
                  <tr>
                    <th scope="col">Reference</th>
                    <th scope="col">Used by</th>
                    <th scope="col">Supplying variable / file directory</th>
                    <th scope="col">Status</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="refRow in secretReferences"
                    :key="refRow.ref"
                    :data-testid="`secret-ref-row-${refRow.ref}`"
                  >
                    <td>
                      <code class="cr-settings-mono">{{ refRow.ref }}</code>
                    </td>
                    <td>
                      <ul class="cr-setting-plain-list">
                        <li v-for="(u, uIdx) in refRow.used_by" :key="uIdx">
                          <span>{{ u.kind }}: {{ u.name }}</span>
                          <span v-if="u.tenant" class="cr-setting-muted"> ({{ u.tenant }})</span>
                        </li>
                      </ul>
                    </td>
                    <td>
                      <ul class="cr-setting-plain-list">
                        <li v-for="ver in refRow.versions" :key="ver.version">
                          <span>v{{ ver.version }}: </span>
                          <code class="cr-settings-mono">{{ ver.username_variable }}</code>,
                          <code class="cr-settings-mono">{{ ver.password_variable }}</code>
                          <span class="cr-setting-muted">
                            (or <code>{{ ver.file_dir_variable }}</code>)
                          </span>
                        </li>
                      </ul>
                    </td>
                    <td>
                      <ul class="cr-setting-plain-list">
                        <li v-for="ver in refRow.versions" :key="ver.version">
                          <StatusBadge
                            :status="ver.resolved ? 'resolved' : 'unresolved'"
                            :tone="ver.resolved ? 'success' : 'warning'"
                            :label="
                              ver.resolved
                                ? `v${ver.version} Resolved (${ver.resolved_from})`
                                : `v${ver.version} Unresolved`
                            "
                            :dot="true"
                          />
                        </li>
                      </ul>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <div v-else class="cr-setting-readonly-box">
            <code>{{ effectiveText }}</code>
          </div>
        </div>
      </div>

      <!-- Validation or server error with stable code -->
      <p
        v-if="errorMessage"
        :id="errId"
        class="cr-field-error cr-setting-error"
        role="alert"
        :data-testid="`setting-error-${item.key}`"
      >
        <span>{{ errorMessage }}</span>
        <code
          v-if="errorCode"
          class="cr-kit-code"
          :data-testid="`setting-error-code-${item.key}`"
        >
          {{ errorCode }}
        </code>
      </p>

      <!-- Read-only explanation -->
      <p
        v-if="readOnlyNote"
        class="cr-setting-readonly-note"
        :data-testid="`setting-readonly-reason-${item.key}`"
      >
        <ShellIcon name="lock" :size="13" />
        <span>{{ readOnlyNote }}</span>
      </p>
    </div>
  </article>
</template>

<style scoped>
.cr-setting-row {
  padding: 18px 0;
  border-bottom: 1px solid var(--cr-border);
}
.cr-setting-row:first-child {
  padding-top: 4px;
}
.cr-setting-row:last-child {
  border-bottom: 0;
  padding-bottom: 4px;
}
.cr-setting-main {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.cr-setting-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.cr-setting-title-wrap {
  min-width: 220px;
  flex: 1;
}
.cr-setting-label {
  font-size: 14.5px;
  font-weight: 650;
  color: var(--cr-ink);
}
.cr-setting-badges {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.cr-setting-desc {
  margin: 0;
  font-size: 13px;
  color: var(--cr-ink-secondary);
  line-height: 1.45;
}
.cr-setting-bounds {
  margin-left: 4px;
  color: var(--cr-ink-muted);
}
.cr-setting-meta-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 16px;
}
.cr-setting-vars {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.cr-setting-var-chip {
  font-family: var(--cr-mono);
  font-size: 11.5px;
  padding: 2px 7px;
  border-radius: 5px;
  background: var(--cr-neutral-bg);
  color: var(--cr-neutral-ink);
  border: 1px solid var(--cr-neutral-border);
}
.cr-setting-effective-wrap {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 12px;
  color: var(--cr-ink-secondary);
}
.cr-setting-effective code,
.cr-setting-pending code {
  font-family: var(--cr-mono);
  font-size: 11.5px;
}
.cr-setting-pending {
  color: var(--cr-warning-ink);
  font-weight: 600;
}
.cr-setting-callout {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border-radius: var(--cr-radius-sm);
  font-size: 12.5px;
}
.cr-setting-callout-warn {
  background: var(--cr-warning-bg);
  color: var(--cr-warning-ink);
  border: 1px solid var(--cr-warning-border);
}
.cr-setting-control-area {
  margin-top: 2px;
}
.cr-setting-switch-wrap {
  display: flex;
  align-items: center;
}
.cr-setting-switch {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  background: transparent;
  border: 1px solid var(--cr-border-strong);
  border-radius: 999px;
  padding: 4px 12px 4px 6px;
  cursor: pointer;
  color: var(--cr-ink);
  font-size: 13px;
  font-weight: 600;
}
.cr-setting-switch:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.cr-setting-switch-track {
  width: 36px;
  height: 20px;
  border-radius: 999px;
  background: var(--cr-neutral-border);
  position: relative;
  transition: background 0.14s ease;
}
.cr-setting-switch.is-on .cr-setting-switch-track {
  background: var(--cr-primary);
}
.cr-setting-switch-thumb {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: #ffffff;
  transition: transform 0.14s ease;
}
.cr-setting-switch.is-on .cr-setting-switch-thumb {
  transform: translateX(16px);
}
.cr-setting-number-wrap {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  max-width: 320px;
}
.cr-setting-num-input {
  width: 180px;
}
.cr-setting-unit-tag {
  font-family: var(--cr-mono);
  font-size: 12px;
  font-weight: 600;
  color: var(--cr-ink-secondary);
  padding: 4px 8px;
  border-radius: 6px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
}
.cr-setting-text-wrap {
  max-width: 360px;
}
.cr-setting-path-wrap {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  max-width: 560px;
}
.cr-setting-path-wrap .cr-input {
  flex: 1;
  min-width: 260px;
}
.cr-setting-secret-ref-col {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-width: 560px;
}
.cr-setting-secret-detail {
  font-size: 12px;
  color: var(--cr-ink-secondary);
}
.cr-setting-secret-detail code,
.cr-settings-mono {
  font-family: var(--cr-mono);
  font-size: 11.5px;
}
.cr-settings-mono-input {
  font-family: var(--cr-mono);
  font-size: 13px;
}
.cr-setting-list-wrap {
  max-width: 560px;
}
.cr-setting-readonly-box {
  padding: 8px 12px;
  border-radius: var(--cr-radius-sm);
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  font-size: 13px;
  color: var(--cr-ink);
}
.cr-setting-ro-list,
.cr-setting-plain-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.cr-setting-object-fieldset {
  margin-bottom: 0;
}
.cr-setting-object-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 8px 16px;
}
.cr-setting-status-card {
  border: 1px solid var(--cr-border);
  border-radius: var(--cr-radius);
  background: var(--cr-surface-subtle);
  padding: 12px 14px;
}
.cr-setting-kv-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
  gap: 10px 16px;
  font-size: 13px;
}
.cr-setting-kv-label {
  display: block;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--cr-ink-secondary);
  margin-bottom: 3px;
}
.cr-setting-muted {
  color: var(--cr-ink-muted);
  font-size: 12px;
}
.cr-setting-error {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.cr-setting-readonly-note {
  margin: 0;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--cr-ink-secondary);
}
</style>
