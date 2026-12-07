<script setup lang="ts">
import { computed, useId } from 'vue'
import { looksLikeSecretMaterial } from '../../schema/jsonSchema'

const props = withDefaults(
  defineProps<{
    label: string
    id?: string
    required?: boolean
    help?: string
    error?: string
    /** Stable machine-readable error code shown beside the message (`code` or `errorCode`). */
    code?: string
    errorCode?: string
  }>(),
  { id: undefined, required: false, help: '', error: '', code: '', errorCode: '' },
)

const auto = useId()
const fieldId = computed(() => props.id ?? `cr-ff-${auto}`)
const helpId = computed(() => `${fieldId.value}-help`)
const errorId = computed(() => `${fieldId.value}-error`)
const resolvedCode = computed(() => props.code || props.errorCode || '')
const safeError = computed(() => {
  if (!props.error) return ''
  if (looksLikeSecretMaterial(props.error)) {
    return 'Validation failed because the message contained redacted credential material.'
  }
  return props.error
})
const describedby = computed(
  () => [props.help ? helpId.value : '', safeError.value ? errorId.value : ''].filter(Boolean).join(' ') || undefined,
)
</script>

<template>
  <div class="cr-kit-field" data-testid="form-field">
    <label class="cr-kit-field-label" :for="fieldId"
      >{{ label }}<span v-if="required" class="cr-required-star" aria-hidden="true"> *</span
      ><span v-if="required" class="cr-sr-only"> (required)</span></label
    >
    <slot :id="fieldId" :describedby="describedby" :invalid="!!safeError" :required="required" />
    <p v-if="help" :id="helpId" class="cr-field-desc" data-testid="form-field-help">{{ help }}</p>
    <p v-if="safeError" :id="errorId" class="cr-field-error" role="alert" data-testid="form-field-error">
      {{ safeError }}<code v-if="resolvedCode" class="cr-kit-code" data-testid="form-field-error-code">{{ resolvedCode }}</code>
    </p>
  </div>
</template>
