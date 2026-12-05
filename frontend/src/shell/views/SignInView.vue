<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiError } from '../api/client'
import { useAuth } from '../auth/store'
import ErrorBanner from '../components/ErrorBanner.vue'
import ShellIcon from '../components/ShellIcon.vue'
import { t } from '../i18n/strings'

const auth = useAuth()
const route = useRoute()
const router = useRouter()

const loginId = `cr-signin-login-${useId()}`
const passwordId = `cr-signin-password-${useId()}`

const login = ref('')
const password = ref('')
const submitting = ref(false)
const submitError = ref<ApiError | { code: string; message: string } | null>(null)

const showExpiredNotice = computed(
  () => auth.state.sessionExpired || route.query.expired === '1',
)

async function onSubmit() {
  const cleanLogin = login.value.trim()
  if (!cleanLogin || !password.value) {
    submitError.value = {
      code: 'missing_credentials',
      message: t('auth.missingCredentials'),
    }
    return
  }
  submitting.value = true
  submitError.value = null
  try {
    await auth.signIn(cleanLogin, password.value)
    password.value = ''
    const destination = auth.consumeRedirect(route.query.redirect)
    await router.replace(destination)
  } catch (err) {
    password.value = ''
    if (err instanceof ApiError) {
      submitError.value = err
    } else if (err instanceof Error) {
      submitError.value = { code: 'sign_in_failed', message: err.message }
    } else {
      submitError.value = { code: 'sign_in_failed', message: 'Sign-in failed.' }
    }
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <main class="cr-auth-page" data-testid="sign-in-view">
    <div class="cr-auth-card">
      <div class="cr-auth-brand">
        <div class="cr-brand-mark" aria-hidden="true">
          <ShellIcon name="brand" :size="20" />
        </div>
        <div>
          <h1>{{ t('auth.signInTitle') }}</h1>
          <p class="cr-auth-subtitle">{{ t('auth.signInSubtitle') }}</p>
        </div>
      </div>

      <div
        v-if="showExpiredNotice"
        class="cr-banner cr-banner-warning"
        role="status"
        data-testid="session-expired-banner"
      >
        <ShellIcon name="warning" :size="18" />
        <span>{{ t('auth.sessionExpiredBanner') }}</span>
      </div>

      <div
        v-else-if="auth.state.signedOutNotice"
        class="cr-banner cr-banner-info"
        role="status"
        data-testid="signed-out-banner"
      >
        <ShellIcon name="info" :size="18" />
        <span>{{ t('auth.signedOutBanner') }}</span>
      </div>

      <ErrorBanner
        v-if="submitError"
        :error="submitError"
        dismissible
        @dismiss="submitError = null"
      />

      <form novalidate data-testid="sign-in-form" @submit.prevent="onSubmit">
        <div class="cr-field">
          <label class="cr-field-label" :for="loginId">
            {{ t('auth.loginLabel') }}
            <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="loginId"
            v-model="login"
            type="text"
            class="cr-input"
            autocomplete="username"
            :placeholder="t('auth.loginPlaceholder')"
            :disabled="submitting"
            required
            data-testid="sign-in-login"
          />
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="passwordId">
            {{ t('auth.passwordLabel') }}
            <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="passwordId"
            v-model="password"
            type="password"
            class="cr-input"
            autocomplete="current-password"
            :placeholder="t('auth.passwordPlaceholder')"
            :disabled="submitting"
            required
            data-testid="sign-in-password"
          />
        </div>

        <button
          type="submit"
          class="cr-btn cr-btn-primary"
          style="width: 100%; margin-top: 4px; padding: 10px 14px"
          :disabled="submitting"
          data-testid="sign-in-submit"
        >
          <ShellIcon name="lock" :size="16" />
          <span>{{ submitting ? t('auth.signingInButton') : t('auth.signInButton') }}</span>
        </button>
      </form>
    </div>
  </main>
</template>
