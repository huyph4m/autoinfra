<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import ShellIcon from '../components/ShellIcon.vue'
import { t } from '../i18n/strings'

const route = useRoute()

const requiredList = computed<string[]>(() => {
  const raw = typeof route.query.required === 'string' ? route.query.required : ''
  return raw
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean)
})
</script>

<template>
  <section class="cr-card" style="max-width: 580px; margin: 40px auto" data-testid="forbidden-view">
    <div style="display: flex; align-items: center; gap: 12px; margin-bottom: 12px">
      <div
        class="cr-module-icon"
        style="background: var(--cr-danger-bg); color: var(--cr-danger-ink)"
        aria-hidden="true"
      >
        <ShellIcon name="lock" :size="20" />
      </div>
      <div>
        <h1 style="margin: 0; font-size: 20px">{{ t('forbidden.title') }}</h1>
        <code class="cr-error-code" data-testid="forbidden-code">policy_denied</code>
      </div>
    </div>

    <p style="margin: 0 0 14px; color: var(--cr-ink-secondary); line-height: 1.5">
      {{ t('forbidden.description') }}
    </p>

    <div
      v-if="requiredList.length > 0"
      style="margin-bottom: 16px; display: flex; flex-wrap: wrap; align-items: center; gap: 6px"
      data-testid="forbidden-permissions"
    >
      <span style="font-size: 12.5px; color: var(--cr-ink-muted)">Required permission:</span>
      <code
        v-for="perm in requiredList"
        :key="perm"
        class="cr-format-tag"
      >
        {{ perm }}
      </code>
    </div>

    <RouterLink to="/" class="cr-btn cr-btn-primary" data-testid="forbidden-home-link">
      {{ t('forbidden.backHome') }}
    </RouterLink>
  </section>
</template>
