<script setup lang="ts">
import { computed } from 'vue'
import { ApiError } from '../api/client'
import { t } from '../i18n/strings'
import { looksLikeSecretMaterial } from '../schema/jsonSchema'
import ShellIcon from './ShellIcon.vue'

const props = withDefaults(
  defineProps<{
    error?: ApiError | { code?: string; message?: string; retryAfterSeconds?: number | null } | Error | null
    code?: string
    message?: string
    retryable?: boolean
    dismissible?: boolean
  }>(),
  {
    error: null,
    code: undefined,
    message: undefined,
    retryable: false,
    dismissible: false,
  },
)

const emit = defineEmits<{
  retry: []
  dismiss: []
}>()

const resolvedCode = computed(() => {
  if (props.code) return props.code
  const err = props.error
  if (err && typeof err === 'object' && 'code' in err && typeof err.code === 'string' && err.code) {
    return err.code
  }
  return 'unexpected_error'
})

const resolvedMessage = computed(() => {
  const raw =
    props.message ??
    (props.error && typeof props.error === 'object' && 'message' in props.error && typeof props.error.message === 'string'
      ? props.error.message
      : 'An unexpected error occurred.')
  if (looksLikeSecretMaterial(raw)) {
    return 'Operation refused because the message contained redacted credential material.'
  }
  return raw
})

const retryAfter = computed<number | null>(() => {
  const err = props.error
  if (err && typeof err === 'object' && 'retryAfterSeconds' in err && typeof err.retryAfterSeconds === 'number') {
    return err.retryAfterSeconds
  }
  return null
})
</script>

<template>
  <div
    v-if="props.error || props.message || props.code"
    class="cr-banner cr-banner-danger"
    role="alert"
    data-testid="error-banner"
  >
    <ShellIcon name="error" :size="18" />
    <div style="flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 4px">
      <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px">
        <code class="cr-error-code" data-testid="error-code">{{ resolvedCode }}</code>
        <span data-testid="error-message">{{ resolvedMessage }}</span>
      </div>
      <span v-if="retryAfter !== null" style="font-size: 12px">
        Retry recommended after {{ retryAfter }}s.
      </span>
    </div>
    <button
      v-if="props.retryable"
      type="button"
      class="cr-btn cr-btn-sm"
      data-testid="error-retry"
      @click="emit('retry')"
    >
      {{ t('error.retry') }}
    </button>
    <button
      v-if="props.dismissible"
      type="button"
      class="cr-btn cr-btn-sm cr-btn-ghost"
      aria-label="Dismiss error"
      data-testid="error-dismiss"
      @click="emit('dismiss')"
    >
      <ShellIcon name="close" :size="15" />
    </button>
  </div>
</template>
