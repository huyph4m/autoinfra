<script setup lang="ts">
import { useId } from 'vue'

// Panel (§8.2): Grafana-like container with a title, live state, actions and a body.
const props = withDefaults(
  defineProps<{
    title: string
    headingLevel?: 2 | 3
    flush?: boolean
    testId?: string
  }>(),
  { headingLevel: 2, flush: false, testId: undefined },
)
const headingId = `cr-panel-${useId()}`
</script>

<template>
  <section class="cr-panel" :aria-labelledby="headingId" :data-testid="props.testId">
    <header class="cr-panel-head">
      <component :is="`h${props.headingLevel}`" :id="headingId" class="cr-panel-title">
        {{ props.title }}<slot name="title-extra" />
      </component>
      <slot name="actions" />
    </header>
    <div class="cr-panel-body" :class="{ 'is-flush': props.flush }">
      <slot />
    </div>
    <footer v-if="$slots.footer" class="cr-panel-foot">
      <slot name="footer" />
    </footer>
  </section>
</template>
