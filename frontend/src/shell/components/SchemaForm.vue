<script setup lang="ts">
import { computed, reactive, useId, watch } from 'vue'
import {
  type JsonSchemaSubset,
  type SchemaValidationIssue,
  assertSupportedSchema,
  clonePlain,
  defaultForItem,
  extractSchemaDefaults,
  validateAgainstSchema,
} from '../schema/jsonSchema'
import ShellIcon from './ShellIcon.vue'

defineOptions({
  name: 'SchemaForm',
})

const props = withDefaults(
  defineProps<{
    schema: JsonSchemaSubset
    modelValue?: Record<string, unknown>
    pathPrefix?: string
    disabled?: boolean
    /** External server-side field diagnostics keyed by property path (e.g. from T44 `config.hostname`). */
    externalErrors?: Readonly<Record<string, string>>
  }>(),
  {
    modelValue: () => ({}),
    pathPrefix: '',
    disabled: false,
    externalErrors: () => ({}),
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: Record<string, unknown>]
  'update:valid': [valid: boolean]
  validation: [issues: SchemaValidationIssue[]]
  submit: [value: Record<string, unknown>]
}>()

// Fail closed immediately on unsupported schema keywords, types, formats, or depth (Criterion 4).
assertSupportedSchema(props.schema)
watch(
  () => props.schema,
  (next) => {
    assertSupportedSchema(next)
  },
  { deep: true },
)

const baseUid = useId()
const rawNumberDrafts = reactive<Record<string, string>>({})
const numberParseErrors = reactive<Record<string, string>>({})

const effectiveValue = computed<Record<string, unknown>>(() => {
  const defaults = extractSchemaDefaults(props.schema)
  return {
    ...defaults,
    ...(props.modelValue ?? {}),
  }
})

const sortedPropertyNames = computed<string[]>(() => {
  const properties = props.schema.properties ?? {}
  return Object.keys(properties).sort()
})

const requiredSet = computed(() => new Set(props.schema.required ?? []))

const schemaIssues = computed<SchemaValidationIssue[]>(() => {
  const base = validateAgainstSchema(props.schema, effectiveValue.value, props.pathPrefix, {
    rootObject: true,
  })
  const extra: SchemaValidationIssue[] = []
  for (const [fieldPath, msg] of Object.entries(numberParseErrors)) {
    if (msg) extra.push({ path: fieldPath, reason: msg })
  }
  return [...extra, ...base]
})

const issuesByPath = computed(() => {
  const map = new Map<string, string[]>()
  for (const issue of schemaIssues.value) {
    const bucket = map.get(issue.path) ?? []
    bucket.push(issue.reason)
    map.set(issue.path, bucket)
  }
  for (const [extPath, extMsg] of Object.entries(props.externalErrors ?? {})) {
    if (!extMsg) continue
    const bucket = map.get(extPath) ?? []
    bucket.push(extMsg)
    map.set(extPath, bucket)
  }
  return map
})

const isValid = computed(() => schemaIssues.value.length === 0)

watch(
  schemaIssues,
  (issues) => {
    emit('validation', issues)
    emit('update:valid', issues.length === 0)
  },
  { immediate: true },
)

function pathFor(key: string): string {
  return props.pathPrefix ? `${props.pathPrefix}.${key}` : key
}

function domIdFor(key: string): string {
  return `cr-sf-${baseUid}-${pathFor(key).replace(/[^A-Za-z0-9_-]/g, '_')}`
}

function labelFor(key: string, sub: JsonSchemaSubset): string {
  if (sub.title && sub.title.trim()) return sub.title
  return key
    .split(/[_-]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ')
}

function firstErrorFor(fullPath: string): string | null {
  const list = issuesByPath.value.get(fullPath)
  return list && list.length > 0 ? list[0] : null
}

function updateProperty(key: string, nextVal: unknown, isRequired: boolean) {
  const copy: Record<string, unknown> = clonePlain(effectiveValue.value)
  if (nextVal === undefined || (!isRequired && nextVal === '')) {
    delete copy[key]
  } else {
    copy[key] = nextVal
  }
  emit('update:modelValue', copy)
}

function onStringInput(key: string, isRequired: boolean, event: Event) {
  const val = (event.target as HTMLInputElement | HTMLSelectElement).value
  updateProperty(key, val, isRequired)
}

function onEnumChange(key: string, sub: JsonSchemaSubset, isRequired: boolean, event: Event) {
  const idx = Number((event.target as HTMLSelectElement).value)
  const options = sub.enum ?? []
  if (Number.isNaN(idx) || idx < 0 || idx >= options.length) {
    updateProperty(key, undefined, isRequired)
    return
  }
  updateProperty(key, clonePlain(options[idx]), isRequired)
}

function selectedEnumIndex(sub: JsonSchemaSubset, currentVal: unknown): number {
  const options = sub.enum ?? []
  return options.findIndex((opt) => JSON.stringify(opt) === JSON.stringify(currentVal))
}

function displayNumberValue(fullPath: string, currentVal: unknown): string {
  if (fullPath in rawNumberDrafts) return rawNumberDrafts[fullPath]
  if (typeof currentVal === 'number' && Number.isFinite(currentVal)) return String(currentVal)
  return ''
}

function onNumberInput(key: string, sub: JsonSchemaSubset, isRequired: boolean, event: Event) {
  const fullPath = pathFor(key)
  const raw = (event.target as HTMLInputElement).value
  rawNumberDrafts[fullPath] = raw
  const trimmed = raw.trim()
  if (trimmed === '') {
    delete numberParseErrors[fullPath]
    updateProperty(key, undefined, isRequired)
    return
  }
  const parsed = Number(trimmed)
  if (!Number.isFinite(parsed)) {
    numberParseErrors[fullPath] = `expected ${sub.type ?? 'number'}`
    return
  }
  if (sub.type === 'integer' && !Number.isInteger(parsed)) {
    numberParseErrors[fullPath] = 'expected integer'
    return
  }
  delete numberParseErrors[fullPath]
  updateProperty(key, parsed, isRequired)
}

function onBooleanChange(key: string, event: Event) {
  const checked = (event.target as HTMLInputElement).checked
  updateProperty(key, checked, true)
}

function arrayValueFor(key: string): unknown[] {
  const val = effectiveValue.value[key]
  return Array.isArray(val) ? val : []
}

function addArrayItem(key: string, sub: JsonSchemaSubset) {
  const current = [...arrayValueFor(key)]
  current.push(defaultForItem(sub.items))
  updateProperty(key, current, true)
}

function removeArrayItem(key: string, idx: number, isRequired: boolean) {
  const current = [...arrayValueFor(key)]
  current.splice(idx, 1)
  updateProperty(key, current, isRequired)
}

function updateArrayPrimitiveItem(
  key: string,
  idx: number,
  itemSchema: JsonSchemaSubset | undefined,
  raw: string | boolean,
) {
  const current = [...arrayValueFor(key)]
  const itemPath = `${pathFor(key)}[${idx}]`
  if (itemSchema?.type === 'boolean') {
    current[idx] = Boolean(raw)
  } else if (itemSchema?.type === 'integer' || itemSchema?.type === 'number') {
    const str = String(raw).trim()
    const num = Number(str)
    if (str === '' || !Number.isFinite(num) || (itemSchema.type === 'integer' && !Number.isInteger(num))) {
      numberParseErrors[itemPath] = `expected ${itemSchema.type}`
    } else {
      delete numberParseErrors[itemPath]
      current[idx] = num
    }
  } else {
    current[idx] = String(raw)
  }
  updateProperty(key, current, true)
}

function updateArrayObjectItem(key: string, idx: number, nextObj: Record<string, unknown>) {
  const current = [...arrayValueFor(key)]
  current[idx] = nextObj
  updateProperty(key, current, true)
}

function onFormSubmit() {
  if (!isValid.value) return
  emit('submit', clonePlain(effectiveValue.value))
}
</script>

<template>
  <div class="cr-schema-form" data-testid="schema-form" @keydown.enter.ctrl.prevent="onFormSubmit">
    <template v-for="key in sortedPropertyNames" :key="key">
      <template v-if="props.schema.properties?.[key]">
        <!-- Nested Object -->
        <fieldset
          v-if="
            props.schema.properties[key].type === 'object' ||
            Boolean(props.schema.properties[key].properties)
          "
          class="cr-fieldset"
          :data-testid="`schema-object-${pathFor(key)}`"
        >
          <legend>
            {{ labelFor(key, props.schema.properties[key]) }}
            <span v-if="requiredSet.has(key)" class="cr-required-star" aria-hidden="true">*</span>
          </legend>
          <p v-if="props.schema.properties[key].description" class="cr-field-desc" style="margin-bottom: 10px">
            {{ props.schema.properties[key].description }}
          </p>
          <SchemaForm
            :schema="props.schema.properties[key]"
            :model-value="(effectiveValue[key] as Record<string, unknown>) ?? {}"
            :path-prefix="pathFor(key)"
            :disabled="props.disabled"
            :external-errors="props.externalErrors"
            @update:model-value="(v) => updateProperty(key, v, requiredSet.has(key))"
          />
        </fieldset>

        <!-- Boolean Checkbox -->
        <div
          v-else-if="props.schema.properties[key].type === 'boolean'"
          class="cr-field"
        >
          <label class="cr-checkbox-row" :for="domIdFor(key)">
            <input
              :id="domIdFor(key)"
              type="checkbox"
              :checked="Boolean(effectiveValue[key])"
              :disabled="props.disabled || props.schema.properties[key].const !== undefined"
              :aria-invalid="Boolean(firstErrorFor(pathFor(key)))"
              :aria-describedby="
                firstErrorFor(pathFor(key))
                  ? `${domIdFor(key)}-err`
                  : props.schema.properties[key].description
                    ? `${domIdFor(key)}-desc`
                    : undefined
              "
              :data-testid="`schema-field-${pathFor(key)}`"
              @change="onBooleanChange(key, $event)"
            />
            <span>{{ labelFor(key, props.schema.properties[key]) }}</span>
          </label>
          <p
            v-if="props.schema.properties[key].description"
            :id="`${domIdFor(key)}-desc`"
            class="cr-field-desc"
          >
            {{ props.schema.properties[key].description }}
          </p>
          <p
            v-if="firstErrorFor(pathFor(key))"
            :id="`${domIdFor(key)}-err`"
            class="cr-field-error"
            role="alert"
            :data-testid="`schema-error-${pathFor(key)}`"
          >
            {{ firstErrorFor(pathFor(key)) }}
          </p>
        </div>

        <!-- Array Field -->
        <div
          v-else-if="props.schema.properties[key].type === 'array'"
          class="cr-field"
          :data-testid="`schema-array-${pathFor(key)}`"
        >
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px">
            <span class="cr-field-label">
              {{ labelFor(key, props.schema.properties[key]) }}
              <span v-if="requiredSet.has(key)" class="cr-required-star" aria-hidden="true">*</span>
            </span>
            <button
              type="button"
              class="cr-btn cr-btn-sm"
              :disabled="
                props.disabled ||
                (props.schema.properties[key].maxItems !== undefined &&
                  arrayValueFor(key).length >= props.schema.properties[key].maxItems!)
              "
              :data-testid="`schema-array-add-${pathFor(key)}`"
              @click="addArrayItem(key, props.schema.properties[key])"
            >
              <ShellIcon name="plus" :size="14" />
              Add item
            </button>
          </div>
          <p v-if="props.schema.properties[key].description" class="cr-field-desc">
            {{ props.schema.properties[key].description }}
          </p>

          <div class="cr-array-list">
            <div
              v-for="(item, idx) in arrayValueFor(key)"
              :key="idx"
              class="cr-array-row"
            >
              <div class="cr-array-row-body">
                <SchemaForm
                  v-if="props.schema.properties[key].items?.type === 'object'"
                  :schema="props.schema.properties[key].items!"
                  :model-value="(item as Record<string, unknown>) ?? {}"
                  :path-prefix="`${pathFor(key)}[${idx}]`"
                  :disabled="props.disabled"
                  :external-errors="props.externalErrors"
                  @update:model-value="(v) => updateArrayObjectItem(key, idx, v)"
                />
                <input
                  v-else
                  :type="
                    props.schema.properties[key].items?.type === 'integer' ||
                    props.schema.properties[key].items?.type === 'number'
                      ? 'number'
                      : 'text'
                  "
                  class="cr-input"
                  :class="{ invalid: Boolean(firstErrorFor(`${pathFor(key)}[${idx}]`)) }"
                  :value="String(item ?? '')"
                  :disabled="props.disabled"
                  :aria-label="`${labelFor(key, props.schema.properties[key])} item ${idx + 1}`"
                  :data-testid="`schema-field-${pathFor(key)}-${idx}`"
                  @input="
                    updateArrayPrimitiveItem(
                      key,
                      idx,
                      props.schema.properties[key].items,
                      ($event.target as HTMLInputElement).value,
                    )
                  "
                />
                <p
                  v-if="firstErrorFor(`${pathFor(key)}[${idx}]`)"
                  class="cr-field-error"
                  role="alert"
                  :data-testid="`schema-error-${pathFor(key)}-${idx}`"
                >
                  {{ firstErrorFor(`${pathFor(key)}[${idx}]`) }}
                </p>
              </div>
              <button
                type="button"
                class="cr-btn cr-btn-sm cr-btn-ghost"
                :aria-label="`Remove ${labelFor(key, props.schema.properties[key])} item ${idx + 1}`"
                :disabled="props.disabled"
                :data-testid="`schema-array-remove-${pathFor(key)}-${idx}`"
                @click="removeArrayItem(key, idx, requiredSet.has(key))"
              >
                <ShellIcon name="trash" :size="15" />
              </button>
            </div>
          </div>

          <p
            v-if="firstErrorFor(pathFor(key))"
            class="cr-field-error"
            role="alert"
            :data-testid="`schema-error-${pathFor(key)}`"
          >
            {{ firstErrorFor(pathFor(key)) }}
          </p>
        </div>

        <!-- Scalar Field: Enum / Const / Number / Integer / String -->
        <div v-else class="cr-field">
          <label class="cr-field-label" :for="domIdFor(key)">
            <span>{{ labelFor(key, props.schema.properties[key]) }}</span>
            <span v-if="requiredSet.has(key)" class="cr-required-star" aria-hidden="true">*</span>
            <span v-if="props.schema.properties[key].format" class="cr-format-tag">
              {{ props.schema.properties[key].format }}
            </span>
          </label>

          <!-- Enum Select -->
          <select
            v-if="props.schema.properties[key].enum"
            :id="domIdFor(key)"
            class="cr-select"
            :class="{ invalid: Boolean(firstErrorFor(pathFor(key))) }"
            :value="selectedEnumIndex(props.schema.properties[key], effectiveValue[key])"
            :disabled="props.disabled"
            :aria-invalid="Boolean(firstErrorFor(pathFor(key)))"
            :aria-describedby="
              firstErrorFor(pathFor(key))
                ? `${domIdFor(key)}-err`
                : props.schema.properties[key].description
                  ? `${domIdFor(key)}-desc`
                  : undefined
            "
            :data-testid="`schema-field-${pathFor(key)}`"
            @change="onEnumChange(key, props.schema.properties[key], requiredSet.has(key), $event)"
          >
            <option v-if="!requiredSet.has(key)" :value="-1">— Select —</option>
            <option
              v-for="(opt, optIdx) in props.schema.properties[key].enum"
              :key="optIdx"
              :value="optIdx"
            >
              {{ String(opt) }}
            </option>
          </select>

          <!-- Integer / Number Input -->
          <input
            v-else-if="
              props.schema.properties[key].type === 'integer' ||
              props.schema.properties[key].type === 'number'
            "
            :id="domIdFor(key)"
            type="number"
            class="cr-input"
            :class="{ invalid: Boolean(firstErrorFor(pathFor(key))) }"
            :step="props.schema.properties[key].type === 'integer' ? 1 : 'any'"
            :min="props.schema.properties[key].minimum"
            :max="props.schema.properties[key].maximum"
            :value="displayNumberValue(pathFor(key), effectiveValue[key])"
            :disabled="props.disabled || props.schema.properties[key].const !== undefined"
            :aria-invalid="Boolean(firstErrorFor(pathFor(key)))"
            :aria-describedby="
              firstErrorFor(pathFor(key))
                ? `${domIdFor(key)}-err`
                : props.schema.properties[key].description
                  ? `${domIdFor(key)}-desc`
                  : undefined
            "
            :data-testid="`schema-field-${pathFor(key)}`"
            @input="onNumberInput(key, props.schema.properties[key], requiredSet.has(key), $event)"
          />

          <!-- String Input -->
          <input
            v-else
            :id="domIdFor(key)"
            type="text"
            class="cr-input"
            :class="{ invalid: Boolean(firstErrorFor(pathFor(key))) }"
            :value="effectiveValue[key] !== undefined ? String(effectiveValue[key]) : ''"
            :minlength="props.schema.properties[key].minLength"
            :maxlength="props.schema.properties[key].maxLength"
            :readonly="props.schema.properties[key].const !== undefined"
            :disabled="props.disabled"
            :aria-invalid="Boolean(firstErrorFor(pathFor(key)))"
            :aria-describedby="
              firstErrorFor(pathFor(key))
                ? `${domIdFor(key)}-err`
                : props.schema.properties[key].description
                  ? `${domIdFor(key)}-desc`
                  : undefined
            "
            :data-testid="`schema-field-${pathFor(key)}`"
            @input="onStringInput(key, requiredSet.has(key), $event)"
          />

          <p
            v-if="props.schema.properties[key].description"
            :id="`${domIdFor(key)}-desc`"
            class="cr-field-desc"
          >
            {{ props.schema.properties[key].description }}
          </p>
          <p
            v-if="firstErrorFor(pathFor(key))"
            :id="`${domIdFor(key)}-err`"
            class="cr-field-error"
            role="alert"
            :data-testid="`schema-error-${pathFor(key)}`"
          >
            {{ firstErrorFor(pathFor(key)) }}
          </p>
        </div>
      </template>
    </template>
  </div>
</template>
