<script setup lang="ts">
import ShellIconGlyph from '../../../shell/components/Icon.vue'

// Designer glyphs now come from the shared original icon set (§8.1, UX-044).
const props = defineProps<{ name: string; size?: number }>()
</script>

<template>
  <ShellIconGlyph :name="props.name" :size="props.size ?? 18" fallback="vm" />
</template>
