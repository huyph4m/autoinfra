<script setup lang="ts">
import { ref, useId } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { ApiError, ErrorBanner, ShellIcon, useToasts } from '../../../shell'
import { adminApi } from '../api'

const route = useRoute()
const router = useRouter()
const toasts = useToasts()

const modeId = `cr-redeem-mode-${useId()}`
const tokenId = `cr-redeem-token-${useId()}`
const pwId = `cr-redeem-pw-${useId()}`

const mode = ref<'invitation' | 'reset'>(route.query.mode === 'reset' ? 'reset' : 'invitation')
const token = ref('')
const password = ref('')
const submitting = ref(false)
const submitError = ref<ApiError | { code: string; message: string } | null>(null)

async function onSubmit() {
  const cleanToken = token.value.trim()
  if (!cleanToken || !password.value) {
    submitError.value = {
      code: 'missing_fields',
      message: 'Enter both the one-time token and your new password.',
    }
    return
  }
  submitting.value = true
  submitError.value = null
  try {
    if (mode.value === 'invitation') {
      const user = await adminApi.acceptInvitation(cleanToken, password.value)
      toasts.success(`Account ${user.login} activated. Sign in with your new password.`)
    } else {
      const user = await adminApi.completeReset(cleanToken, password.value)
      toasts.success(`Password updated for ${user.login}. Sign in with your new password.`)
    }
    token.value = ''
    password.value = ''
    await router.replace('/sign-in')
  } catch (err) {
    password.value = ''
    if (err instanceof ApiError) {
      submitError.value = err
    } else if (err instanceof Error) {
      submitError.value = { code: 'token_redemption_failed', message: err.message }
    } else {
      submitError.value = { code: 'token_redemption_failed', message: 'Token redemption failed.' }
    }
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <main class="cr-auth-page" data-testid="accept-invitation-view">
    <div class="cr-auth-card">
      <div class="cr-auth-brand">
        <div class="cr-brand-mark" aria-hidden="true">
          <ShellIcon name="key" :size="20" />
        </div>
        <div>
          <h1>{{ mode === 'invitation' ? 'Activate Platform Account' : 'Complete Password Reset' }}</h1>
          <p class="cr-auth-subtitle">
            Redeem your one-time administrator token and set an account password.
          </p>
        </div>
      </div>

      <ErrorBanner
        v-if="submitError"
        :error="submitError"
        dismissible
        @dismiss="submitError = null"
      />

      <form novalidate data-testid="redeem-token-form" @submit.prevent="onSubmit">
        <div class="cr-field">
          <label class="cr-field-label" :for="modeId">Action</label>
          <select
            :id="modeId"
            v-model="mode"
            class="cr-select"
            :disabled="submitting"
            data-testid="redeem-mode-select"
          >
            <option value="invitation">Accept invitation</option>
            <option value="reset">Complete credential reset</option>
          </select>
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="tokenId">
            One-time token <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="tokenId"
            v-model="token"
            type="password"
            class="cr-input"
            autocomplete="off"
            placeholder="Paste one-time token"
            :disabled="submitting"
            required
            data-testid="redeem-token-input"
          />
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="pwId">
            New password <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="pwId"
            v-model="password"
            type="password"
            class="cr-input"
            autocomplete="new-password"
            placeholder="Choose a strong password"
            :disabled="submitting"
            required
            data-testid="redeem-password-input"
          />
        </div>

        <button
          type="submit"
          class="cr-btn cr-btn-primary"
          style="width: 100%; margin-top: 4px; padding: 10px 14px"
          :disabled="submitting"
          data-testid="redeem-submit-btn"
        >
          <ShellIcon name="check" :size="16" />
          <span>{{ submitting ? 'Submitting…' : mode === 'invitation' ? 'Activate account' : 'Set new password' }}</span>
        </button>
      </form>

      <div style="text-align: center; font-size: 13px">
        <RouterLink to="/sign-in" style="color: var(--cr-ink); font-weight: 600" data-testid="redeem-back-signin">
          Back to sign in
        </RouterLink>
      </div>
    </div>
  </main>
</template>
