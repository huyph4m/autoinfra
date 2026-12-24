<script setup lang="ts">
import { RouterLink } from 'vue-router'
import type { Crumb } from '../../navigation/breadcrumbs'
import Icon from '../Icon.vue'

// Breadcrumbs (§6.4, §8.3): Area › List › Object › Tab; the current crumb is not a link.
const props = defineProps<{ crumbs: readonly Crumb[] }>()
</script>

<template>
  <nav class="cr-breadcrumbs" aria-label="Breadcrumb" data-testid="shell-breadcrumbs">
    <ol>
      <li v-for="(crumb, index) in props.crumbs" :key="`${index}-${crumb.label}`">
        <Icon v-if="index > 0" class="cr-crumb-sep" name="chevron-right" :size="14" />
        <span
          v-if="index === props.crumbs.length - 1"
          class="cr-crumb-current"
          aria-current="page"
          :title="crumb.id"
          data-testid="shell-page-title"
        >{{ crumb.label }}</span>
        <RouterLink v-else-if="crumb.to" :to="crumb.to" :title="crumb.id">{{ crumb.label }}</RouterLink>
        <span v-else class="cr-crumb-current" :title="crumb.id">{{ crumb.label }}</span>
      </li>
    </ol>
  </nav>
</template>
