<script setup lang="ts">
import { useId } from 'vue'
import ShellIcon from '../ShellIcon.vue'
import type { SettingsLink } from './kitLogic'

defineProps<{
  title: string
  description?: string
  icon?: string
  links: SettingsLink[]
}>()

const titleId = `cr-sd-${useId()}`
</script>

<template>
  <section class="cr-kit-sd cr-card" data-testid="settings-directory" :aria-labelledby="titleId">
    <header class="cr-kit-sd-head">
      <span class="cr-module-icon" aria-hidden="true"><ShellIcon :name="icon ?? 'settings'" :size="20" /></span>
      <div>
        <h2 :id="titleId" class="cr-kit-sd-title">{{ title }}</h2>
        <p v-if="description" class="cr-kit-sd-desc">{{ description }}</p>
      </div>
    </header>
    <ul class="cr-kit-sd-grid" role="list">
      <li v-for="link in links" :key="link.id">
        <router-link :to="link.to" class="cr-kit-sd-link" :data-testid="`settings-link-${link.id}`">
          {{ link.label }}<span v-if="link.external" aria-hidden="true"> ↗</span>
          <span v-if="link.description" class="cr-kit-sd-link-desc">{{ link.description }}</span>
        </router-link>
      </li>
    </ul>
  </section>
</template>
