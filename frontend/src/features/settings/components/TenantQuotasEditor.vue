<script setup lang="ts">
import { ref, useId } from 'vue'
import { ShellIcon } from '../../../shell'
import { QUOTA_DIMENSION_KEYS, type QuotaDimensionKey } from '../types'
import { QUOTA_DIMENSION_LABELS, type TenantQuotaRowDraft } from '../validation'

const props = defineProps<{
  modelValue: TenantQuotaRowDraft[]
  disabled: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [rows: TenantQuotaRowDraft[]]
}>()

const uid = useId()
const newTenantInputId = `cr-tq-new-${uid}`
const newTenantName = ref('')
const addError = ref('')
let rowCounter = 0

function cloneRows(): TenantQuotaRowDraft[] {
  return props.modelValue.map((r) => ({
    id: r.id,
    tenant: r.tenant,
    limits: { ...r.limits },
  }))
}

function updateCell(index: number, dim: QuotaDimensionKey, rawVal: string) {
  const next = cloneRows()
  if (!next[index]) return
  next[index].limits[dim] = rawVal
  emit('update:modelValue', next)
}

function updateTenantName(index: number, rawName: string) {
  const next = cloneRows()
  if (!next[index]) return
  next[index].tenant = rawName
  emit('update:modelValue', next)
}

function removeRow(index: number) {
  const next = cloneRows()
  next.splice(index, 1)
  emit('update:modelValue', next)
}

function addTenantRow() {
  const trimmed = newTenantName.value.trim()
  if (!trimmed) {
    addError.value = 'Enter a tenant identifier before adding a row.'
    return
  }
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$/.test(trimmed)) {
    addError.value = 'Tenant identifier may contain only letters, digits, ., _, and -.'
    return
  }
  if (props.modelValue.some((r) => r.tenant.trim() === trimmed)) {
    addError.value = `Tenant "${trimmed}" already has a quota row.`
    return
  }
  addError.value = ''
  rowCounter += 1
  const next = cloneRows()
  next.push({
    id: `tq-new-${uid}-${rowCounter}`,
    tenant: trimmed,
    limits: {
      vcpu: '16',
      memory_mb: '32768',
      storage_gb: '500',
      physical_duts: '0',
      generator_ports: '0',
      licenses: '0',
      access_grants: '10',
    },
  })
  newTenantName.value = ''
  emit('update:modelValue', next)
}
</script>

<template>
  <div class="cr-tq-editor" data-testid="tenant-quotas-grid">
    <div v-if="modelValue.length === 0" class="cr-tq-empty" data-testid="tenant-quotas-empty">
      No per-tenant overrides configured in Settings (policy bundle defaults apply; tenants without
      a limit are denied).
    </div>

    <div v-else class="cr-table-scroll cr-tq-table-wrap">
      <table class="cr-table cr-tq-table">
        <caption>Per-tenant resource quota limits</caption>
        <thead>
          <tr>
            <th scope="col">Tenant</th>
            <th v-for="dim in QUOTA_DIMENSION_KEYS" :key="dim" scope="col">
              {{ QUOTA_DIMENSION_LABELS[dim] }}
            </th>
            <th v-if="!disabled" scope="col">Actions</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="(row, idx) in modelValue"
            :key="row.id"
            :data-testid="`tenant-quota-row-${row.tenant || idx}`"
          >
            <td>
              <input
                type="text"
                class="cr-input cr-tq-tenant-input"
                :value="row.tenant"
                :disabled="disabled"
                :aria-label="`Tenant identifier for row ${idx + 1}`"
                :data-testid="`tq-tenant-${idx}`"
                @input="updateTenantName(idx, ($event.target as HTMLInputElement).value)"
              />
            </td>
            <td v-for="dim in QUOTA_DIMENSION_KEYS" :key="dim">
              <input
                type="number"
                min="0"
                step="1"
                class="cr-input cr-tq-num-input"
                :value="row.limits[dim]"
                :disabled="disabled"
                :aria-label="`${row.tenant || `Row ${idx + 1}`} ${QUOTA_DIMENSION_LABELS[dim]}`"
                :data-testid="`tq-${row.tenant || idx}-${dim}`"
                @input="updateCell(idx, dim, ($event.target as HTMLInputElement).value)"
              />
            </td>
            <td v-if="!disabled">
              <button
                type="button"
                class="cr-btn cr-btn-sm"
                :aria-label="`Remove quota row for ${row.tenant || `row ${idx + 1}`}`"
                :data-testid="`tq-remove-${row.tenant || idx}`"
                @click="removeRow(idx)"
              >
                <ShellIcon name="trash" :size="14" />
                <span>Remove</span>
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="!disabled" class="cr-tq-add-bar">
      <div class="cr-tq-add-field">
        <label :for="newTenantInputId" class="cr-kit-field-label">Add tenant quota row</label>
        <div class="cr-tq-add-controls">
          <input
            :id="newTenantInputId"
            v-model="newTenantName"
            type="text"
            class="cr-input"
            placeholder="e.g. cyber-ops"
            data-testid="tq-add-tenant-input"
            @keydown.enter.prevent="addTenantRow"
          />
          <button
            type="button"
            class="cr-btn"
            data-testid="tq-add-tenant-btn"
            @click="addTenantRow"
          >
            <ShellIcon name="plus" :size="14" />
            <span>Add tenant</span>
          </button>
        </div>
        <p v-if="addError" class="cr-field-error" role="alert" data-testid="tq-add-error">
          {{ addError }}
        </p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.cr-tq-editor {
  display: flex;
  flex-direction: column;
  gap: 12px;
  width: 100%;
}
.cr-tq-empty {
  padding: 12px 14px;
  border-radius: var(--cr-radius);
  border: 1px dashed var(--cr-border-strong);
  background: var(--cr-surface-subtle);
  color: var(--cr-ink-secondary);
  font-size: 13px;
}
.cr-tq-table-wrap {
  border: 1px solid var(--cr-border);
  border-radius: var(--cr-radius);
}
.cr-tq-table th,
.cr-tq-table td {
  padding: 8px 10px;
}
.cr-tq-tenant-input {
  min-width: 110px;
  font-family: var(--cr-mono);
  font-size: 12.5px;
}
.cr-tq-num-input {
  min-width: 82px;
}
.cr-tq-add-bar {
  padding-top: 4px;
}
.cr-tq-add-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-width: 420px;
}
.cr-tq-add-controls {
  display: flex;
  gap: 8px;
}
</style>
