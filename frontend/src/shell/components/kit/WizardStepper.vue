<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { requestConfirmation } from '../../composables/confirm'
import { looksLikeSecretMaterial } from '../../schema/jsonSchema'
import {
  type WizardStepDef,
  type WizardState,
  hasEnteredData,
  wizardBack,
  wizardNext,
  wizardStepStates,
} from './kitLogic'

const props = withDefaults(
  defineProps<{
    steps: WizardStepDef[]
    /** Entered form data owned by the caller; used only to decide whether Cancel must confirm. */
    data?: unknown
    modelValue?: number
    finishLabel?: string
    busy?: boolean
  }>(),
  { data: undefined, modelValue: 0, finishLabel: 'Finish', busy: false },
)
const emit = defineEmits<{
  'update:modelValue': [index: number]
  finish: []
  cancel: []
  invalid: [error: string]
}>()

const state = ref<WizardState>({ index: props.modelValue, reached: props.modelValue, error: '' })
const heading = ref<HTMLElement | null>(null)

watch(
  () => props.modelValue,
  (v) => {
    if (v !== state.value.index) state.value = { ...state.value, index: v, error: '' }
  },
)

const states = computed(() => wizardStepStates(props.steps.length, state.value.index))
const isLast = computed(() => state.value.index >= props.steps.length - 1)
const current = computed(() => props.steps[state.value.index])
const safeError = computed(() => {
  if (!state.value.error) return ''
  return looksLikeSecretMaterial(state.value.error)
    ? 'Step validation failed because the message contained redacted credential material.'
    : state.value.error
})

async function setIndex(next: WizardState) {
  const moved = next.index !== state.value.index
  state.value = next
  if (moved) {
    emit('update:modelValue', next.index)
    await nextTick()
    heading.value?.focus()
  }
}

async function onNext() {
  const result = wizardNext(props.steps, state.value)
  if (result.error) {
    state.value = result
    emit('invalid', result.error)
    return
  }
  if (isLast.value) {
    state.value = result
    emit('finish')
    return
  }
  await setIndex(result)
}

async function onBack() {
  await setIndex(wizardBack(state.value))
}

async function onCancel() {
  if (hasEnteredData(props.data)) {
    const res = await requestConfirmation({
      title: 'Discard entered data?',
      message: 'Cancelling will discard the information you have entered.',
      confirmLabel: 'Discard',
      cancelLabel: 'Keep editing',
      tone: 'danger',
    })
    if (!res.confirmed) return
  }
  emit('cancel')
}
</script>

<template>
  <div class="cr-kit-wizard" data-testid="wizard">
    <ol class="cr-kit-steps" aria-label="Progress">
      <li
        v-for="(step, i) in steps"
        :key="step.id"
        class="cr-kit-step"
        :class="`is-${states[i]}`"
        :aria-current="states[i] === 'current' ? 'step' : undefined"
        :data-state="states[i]"
        :data-testid="`wizard-step-${step.id}`"
      >
        <span class="cr-kit-step-num" aria-hidden="true">{{ states[i] === 'done' ? '✓' : i + 1 }}</span>
        <span class="cr-kit-step-label">{{ step.label }}</span>
        <span class="cr-sr-only">{{ states[i] === 'done' ? ' (completed)' : states[i] === 'current' ? ' (current step)' : ' (upcoming)' }}</span>
      </li>
    </ol>
    <h2 ref="heading" class="cr-kit-wizard-heading" tabindex="-1" data-testid="wizard-heading">
      Step {{ state.index + 1 }} of {{ steps.length }}: {{ current?.label }}
    </h2>
    <p v-if="safeError" class="cr-field-error" role="alert" data-testid="wizard-error">{{ safeError }}</p>
    <div class="cr-kit-wizard-body">
      <slot :name="current?.id" :step="current" :index="state.index" />
    </div>
    <div class="cr-kit-wizard-actions">
      <button type="button" class="cr-btn cr-btn-ghost" data-testid="wizard-cancel" @click="onCancel">Cancel</button>
      <span class="cr-kit-spacer" />
      <button type="button" class="cr-btn" data-testid="wizard-back" :disabled="state.index === 0 || busy" @click="onBack">
        Back
      </button>
      <button type="button" class="cr-btn cr-btn-primary" data-testid="wizard-next" :disabled="busy" @click="onNext">
        {{ isLast ? finishLabel : 'Next' }}
      </button>
    </div>
  </div>
</template>
