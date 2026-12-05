<script setup lang="ts">
import { useDesigner } from '../state/designer'
const d = useDesigner()
</script>

<template>
  <div class="toasts" aria-live="polite">
    <div v-for="t in d.toasts" :key="t.id" class="toast" :class="`t-${t.kind}`" role="status" data-testid="toast" @click="d.dismissToast(t.id)">
      {{ t.text }}
    </div>
  </div>
</template>
