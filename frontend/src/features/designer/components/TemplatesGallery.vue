<script setup lang="ts">
import { computed, ref } from 'vue'
import { paramProblem } from '../model/params'
import type { ParamSpec, TemplateEntry } from '../model/types'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
const chosen = ref<TemplateEntry | null>(null)
const values = ref<Record<string, number | string | boolean>>({})
const errors = ref<Record<string, string>>({})
const name = ref('')

function choose(t: TemplateEntry) {
  chosen.value = t
  values.value = Object.fromEntries(Object.entries(t.variables).map(([k, s]) => [k, s.default]))
  errors.value = {}
  name.value = t.display_name
}

const entries = computed(
  () => Object.entries(chosen.value?.variables ?? {}) as [string, ParamSpec][],
)

function set(key: string, spec: ParamSpec, raw: string | boolean) {
  const value = spec.type === 'integer' ? (raw === '' ? NaN : Number(raw)) : raw
  const problem = paramProblem(spec, value)
  if (problem) errors.value = { ...errors.value, [key]: problem }
  else {
    const { [key]: _x, ...rest } = errors.value
    void _x
    errors.value = rest
    values.value = { ...values.value, [key]: value as number | string | boolean }
  }
}

async function load(createImmediately = false) {
  if (!chosen.value || Object.keys(errors.value).length) return
  await d.loadTemplate(chosen.value, values.value, name.value, createImmediately)
}
</script>

<template>
  <div class="modal-backdrop" @click.self="d.closeDialog()">
    <div
      class="modal wide"
      role="dialog"
      aria-modal="true"
      aria-label="Templates"
      data-testid="templates-gallery"
    >
      <header>
        <h2>Start from a template</h2>
        <button
          type="button"
          class="icon-btn"
          aria-label="Close templates"
          @click="d.closeDialog()"
        >
          <Icon name="close" />
        </button>
      </header>
      <div class="gallery">
        <div class="cards">
          <button
            v-for="t in d.templates"
            :key="t.id"
            type="button"
            class="card"
            :class="{ active: chosen?.id === t.id }"
            :data-testid="`template-${t.id}`"
            @click="choose(t)"
          >
            <strong>{{ t.display_name }}</strong>
            <span class="tags" style="display: flex; gap: 6px; flex-wrap: wrap">
              <em>{{ t.category.replace(/_/g, ' ') }}</em>
              <em>{{ t.safety_class.replace(/_/g, ' ') }}</em>
            </span>
            <span class="desc">{{ t.description }}</span>
          </button>
          <p v-if="d.templates.length === 0" class="muted pad">No templates available.</p>
        </div>
        <form v-if="chosen" class="vars" @submit.prevent="load(false)">
          <h3>{{ chosen.display_name }}</h3>
          <label>
            Scenario name
            <input v-model="name" data-testid="template-name" />
          </label>
          <label v-for="[key, spec] in entries" :key="key">
            {{ key.replace(/_/g, ' ') }}
            <span v-if="spec.unit" class="muted"> ({{ spec.unit }})</span>
            <select
              v-if="spec.type === 'enum' || (spec.type === 'integer' && spec.allowed)"
              :value="String(values[key])"
              :data-testid="`var-${key}`"
              @change="set(key, spec, ($event.target as HTMLSelectElement).value)"
            >
              <option v-for="a in spec.allowed ?? []" :key="String(a)" :value="String(a)">
                {{ a }}
              </option>
            </select>
            <input
              v-else-if="spec.type === 'boolean'"
              type="checkbox"
              :checked="Boolean(values[key])"
              :data-testid="`var-${key}`"
              @change="set(key, spec, ($event.target as HTMLInputElement).checked)"
            />
            <input
              v-else
              type="number"
              :min="spec.min ?? undefined"
              :max="spec.max ?? undefined"
              :value="Number(values[key])"
              :class="{ bad: errors[key] }"
              :data-testid="`var-${key}`"
              @input="set(key, spec, ($event.target as HTMLInputElement).value)"
            />
            <small v-if="errors[key]" class="err" role="alert">{{ errors[key] }}</small>
            <small v-else class="muted">{{ spec.description }}</small>
          </label>
          <div style="display: flex; gap: 8px; flex-wrap: wrap; margin-top: 8px">
            <button
              class="btn primary"
              type="submit"
              data-testid="template-load"
              :disabled="Object.keys(errors).length > 0"
            >
              Load template
            </button>
            <button
              class="btn"
              type="button"
              data-testid="template-create-scenario"
              :disabled="Object.keys(errors).length > 0"
              @click="load(true)"
            >
              Create &amp; save scenario
            </button>
          </div>
        </form>
        <div v-else class="vars placeholder muted">Pick a template to set its variables.</div>
      </div>
    </div>
  </div>
</template>
