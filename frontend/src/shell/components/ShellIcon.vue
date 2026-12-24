<script setup lang="ts">
import Icon from './Icon.vue'

// Kept for existing imports; renders the consolidated Icon set (§8.1).
const props = withDefaults(defineProps<{ name?: string; size?: number }>(), {
  name: 'overview',
  size: 18,
})
</script>

<template>
  <Icon :name="props.name" :size="props.size" fallback="overview" />
</template>
