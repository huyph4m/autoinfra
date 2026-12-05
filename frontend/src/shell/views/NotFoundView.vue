<script setup lang="ts">
import { RouterLink } from 'vue-router'
import ShellIcon from '../components/ShellIcon.vue'
import { t } from '../i18n/strings'
</script>

<template>
  <section class="cr-card" style="max-width: 560px; margin: 40px auto" data-testid="not-found-view">
    <div style="display: flex; align-items: center; gap: 12px; margin-bottom: 12px">
      <div class="cr-module-icon" aria-hidden="true">
        <ShellIcon name="warning" :size="20" />
      </div>
      <div>
        <h1 style="margin: 0; font-size: 20px">{{ t('notFound.title') }}</h1>
        <code class="cr-error-code">route_not_found</code>
      </div>
    </div>
    <p style="margin: 0 0 16px; color: var(--cr-ink-secondary); line-height: 1.5">
      {{ t('notFound.description') }}
    </p>
    <RouterLink to="/" class="cr-btn cr-btn-primary">
      {{ t('notFound.backHome') }}
    </RouterLink>
  </section>
</template>
