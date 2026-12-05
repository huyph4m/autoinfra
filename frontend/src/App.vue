<script setup lang="ts">
import { computed, inject } from 'vue'
import { RouterView, useRoute } from 'vue-router'
import { useAuth } from './shell/auth/store'
import LoadingState from './shell/components/LoadingState.vue'
import ShellLayout from './shell/components/ShellLayout.vue'
import type { FeatureModule } from './shell/registry'
import { SHELL_FEATURES_KEY } from './shell/router'

const auth = useAuth()
const route = useRoute()
const features = inject<readonly FeatureModule[]>(SHELL_FEATURES_KEY, [])

const showShellChrome = computed(() => {
  if (route.meta?.public) return false
  if (auth.state.nonProductionHeaderMode && !auth.isAuthenticated.value) return false
  return auth.isAuthenticated.value
})
</script>

<template>
  <LoadingState v-if="!auth.state.initialized" label="Initializing session…" />
  <ShellLayout v-else-if="showShellChrome" :features="features">
    <RouterView />
  </ShellLayout>
  <RouterView v-else />
</template>
