<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { t } from '../i18n/strings'
import ModalDialog from './ModalDialog.vue'

const props = withDefaults(
  defineProps<{
    open: boolean
    title: string
    message: string
    confirmLabel?: string
    cancelLabel?: string
    tone?: 'danger' | 'primary'
    requireText?: string
    requireReason?: boolean
    reasonLabel?: string
    reasonPlaceholder?: string
    busy?: boolean
  }>(),
  {
    confirmLabel: undefined,
    cancelLabel: undefined,
    tone: 'danger',
    requireText: undefined,
    requireReason: false,
    reasonLabel: undefined,
    reasonPlaceholder: undefined,
    busy: false,
  },
)

const emit = defineEmits<{
  confirm: [payload: { reason: string }]
  cancel: []
}>()

const typedText = ref('')
const reason = ref('')
const textInputId = `cr-confirm-text-${useId()}`
const reasonInputId = `cr-confirm-reason-${useId()}`

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      typedText.value = ''
      reason.value = ''
    }
  },
)

const canConfirm = computed(() => {
  if (props.busy) return false
  if (props.requireText && typedText.value !== props.requireText) return false
  if (props.requireReason && reason.value.trim().length === 0) return false
  return true
})

function onSubmit() {
  if (!canConfirm.value) return
  emit('confirm', { reason: reason.value.trim() })
}
</script>

<template>
  <ModalDialog
    :open="props.open"
    :title="props.title"
    role-type="alertdialog"
    :close-on-backdrop="!props.busy"
    test-id="confirm-dialog"
    @close="emit('cancel')"
  >
    <p style="margin: 0 0 12px; font-size: 14px; line-height: 1.5" data-testid="confirm-message">
      {{ props.message }}
    </p>
    <slot />

    <div v-if="props.requireReason" class="cr-field" style="margin-top: 12px">
      <label class="cr-field-label" :for="reasonInputId">
        {{ props.reasonLabel ?? t('confirm.reasonLabel') }}
        <span class="cr-required-star" aria-hidden="true">*</span>
      </label>
      <input
        :id="reasonInputId"
        v-model="reason"
        type="text"
        class="cr-input"
        :placeholder="props.reasonPlaceholder ?? t('confirm.reasonPlaceholder')"
        data-testid="confirm-reason-input"
      />
    </div>

    <div v-if="props.requireText" class="cr-field" style="margin-top: 12px">
      <label class="cr-field-label" :for="textInputId">
        {{ t('confirm.typeToConfirm', { expected: props.requireText }) }}
        <span class="cr-required-star" aria-hidden="true">*</span>
      </label>
      <input
        :id="textInputId"
        v-model="typedText"
        type="text"
        class="cr-input"
        autocomplete="off"
        data-testid="confirm-text-input"
      />
    </div>

    <template #footer>
      <button
        type="button"
        class="cr-btn"
        :disabled="props.busy"
        data-testid="confirm-cancel"
        @click="emit('cancel')"
      >
        {{ props.cancelLabel ?? t('confirm.cancel') }}
      </button>
      <button
        type="button"
        class="cr-btn"
        :class="props.tone === 'danger' ? 'cr-btn-danger' : 'cr-btn-primary'"
        :disabled="!canConfirm"
        data-testid="confirm-accept"
        @click="onSubmit"
      >
        {{ props.confirmLabel ?? t('confirm.proceed') }}
      </button>
    </template>
  </ModalDialog>
</template>
