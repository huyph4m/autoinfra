<script setup lang="ts">
import { computed, useId } from 'vue'
import { ShellIcon, StatusBadge, type BadgeTone } from '../../../shell'
import { formatCount, formatUtcTimestamp } from '../formatters'
import type { EventLevel, EventListResponse } from '../types'

const props = withDefaults(
  defineProps<{
    eventsPage: EventListResponse | null
    search: string
    level: EventLevel | ''
    loading?: boolean
    simulated?: boolean
  }>(),
  {
    loading: false,
    simulated: false,
  },
)

const emit = defineEmits<{
  'update:search': [q: string]
  'update:level': [level: EventLevel | '']
  page: [offset: number, limit: number]
}>()

const headingId = `cr-virt-events-h-${useId()}`
const searchInputId = `cr-virt-events-q-${useId()}`

const counters = computed(
  () => props.eventsPage?.counters ?? { error: 0, warning: 0, info: 0, total: 0 },
)
const alarms = computed(() => props.eventsPage?.alarms ?? [])
const items = computed(() => props.eventsPage?.items ?? [])
const total = computed(() => props.eventsPage?.total ?? 0)
const limit = computed(() => props.eventsPage?.limit ?? 10)
const offset = computed(() => props.eventsPage?.offset ?? 0)

const anySimulated = computed(() => {
  if (props.simulated) return true
  if (alarms.value.some((a) => a.simulated)) return true
  if (items.value.some((e) => e.simulated)) return true
  return false
})

function levelTone(lvl: string): BadgeTone {
  if (lvl === 'error') return 'danger'
  if (lvl === 'warning') return 'warning'
  return 'info'
}

function toggleLevel(target: EventLevel) {
  emit('update:level', props.level === target ? '' : target)
}
</script>

<template>
  <section
    class="cr-card cr-virt-panel"
    :aria-labelledby="headingId"
    data-testid="virt-events-panel"
  >
    <div class="cr-virt-panel-head">
      <div class="cr-virt-panel-title-wrap">
        <ShellIcon name="audit" :size="16" />
        <h2 :id="headingId" class="cr-virt-panel-title">Events &amp; alarms</h2>
        <StatusBadge
          v-if="anySimulated"
          status="info"
          tone="info"
          label="Simulated"
          :dot="false"
          data-testid="virt-events-simulated-badge"
        />
      </div>
    </div>

    <div class="cr-virt-counters-row" role="group" aria-label="Filter events by severity">
      <button
        type="button"
        class="cr-virt-counter-pill is-danger"
        :class="{ 'is-active': level === 'error' }"
        :aria-pressed="level === 'error'"
        data-testid="events-counter-error"
        @click="toggleLevel('error')"
      >
        <ShellIcon name="error" :size="13" />
        <span>Error</span>
        <strong>{{ formatCount(counters.error) }}</strong>
      </button>
      <button
        type="button"
        class="cr-virt-counter-pill is-warning"
        :class="{ 'is-active': level === 'warning' }"
        :aria-pressed="level === 'warning'"
        data-testid="events-counter-warning"
        @click="toggleLevel('warning')"
      >
        <ShellIcon name="warning" :size="13" />
        <span>Warning</span>
        <strong>{{ formatCount(counters.warning) }}</strong>
      </button>
      <button
        type="button"
        class="cr-virt-counter-pill is-info"
        :class="{ 'is-active': level === 'info' }"
        :aria-pressed="level === 'info'"
        data-testid="events-counter-info"
        @click="toggleLevel('info')"
      >
        <ShellIcon name="info" :size="13" />
        <span>Info</span>
        <strong>{{ formatCount(counters.info) }}</strong>
      </button>
    </div>

    <div v-if="alarms.length > 0" class="cr-virt-alarms-box" data-testid="virt-alarms-list">
      <div class="cr-virt-subhead">
        Triggered alarms ({{ formatCount(alarms.length) }}) — read-only
      </div>
      <ul class="cr-virt-event-items">
        <li
          v-for="a in alarms"
          :key="`${a.platform_id}:${a.alarm_key}:${a.entity_name}`"
          class="cr-virt-event-row"
          :data-testid="`alarm-item-${a.alarm_key}`"
        >
          <div class="cr-virt-event-meta">
            <StatusBadge :status="a.severity" :tone="levelTone(a.severity)" />
            <span class="cr-virt-mono">{{ a.entity_kind }}: {{ a.entity_name }}</span>
            <span class="cr-virt-subtle-note">{{ a.platform_name }}</span>
            <StatusBadge
              v-if="a.simulated"
              status="info"
              tone="info"
              label="Simulated"
              :dot="false"
            />
          </div>
          <div class="cr-virt-event-msg">{{ a.name }}</div>
          <div class="cr-virt-event-ts">{{ formatUtcTimestamp(a.triggered_at) }}</div>
        </li>
      </ul>
    </div>

    <div class="cr-virt-search-wrap">
      <label :for="searchInputId" class="cr-sr-only">Search events and alarms</label>
      <span class="cr-virt-search-icon" aria-hidden="true">
        <ShellIcon name="search" :size="14" />
      </span>
      <input
        :id="searchInputId"
        type="search"
        class="cr-input cr-virt-search-input"
        :value="search"
        placeholder="Search events & alarms…"
        data-testid="events-search-input"
        @input="emit('update:search', ($event.target as HTMLInputElement).value)"
      />
    </div>

    <p v-if="loading && items.length === 0" class="cr-virt-empty-note">Loading events…</p>
    <p v-else-if="items.length === 0" class="cr-virt-empty-note" data-testid="virt-events-empty">
      No events match the current scope and filter.
    </p>

    <ul v-else class="cr-virt-event-items" data-testid="virt-events-list">
      <li
        v-for="ev in items"
        :key="`${ev.platform_id}:${ev.event_id}:${ev.occurred_at}`"
        class="cr-virt-event-row"
        :data-testid="`event-item-${ev.event_id}`"
      >
        <div class="cr-virt-event-meta">
          <StatusBadge :status="ev.level" :tone="levelTone(ev.level)" />
          <span v-if="ev.entity_name" class="cr-virt-mono">
            {{ ev.entity_kind ? `${ev.entity_kind}: ` : '' }}{{ ev.entity_name }}
          </span>
          <span class="cr-virt-subtle-note">{{ ev.platform_name }}</span>
          <StatusBadge
            v-if="ev.simulated"
            status="info"
            tone="info"
            label="Simulated"
            :dot="false"
          />
        </div>
        <div class="cr-virt-event-msg">{{ ev.message }}</div>
        <div class="cr-virt-event-ts">{{ formatUtcTimestamp(ev.occurred_at) }}</div>
      </li>
    </ul>

    <div class="cr-virt-inline-pager" data-testid="events-pager">
      <span data-testid="events-summary">
        <template v-if="total === 0">0 events</template>
        <template v-else>
          {{ formatCount(offset + 1) }}–{{ formatCount(Math.min(total, offset + items.length)) }}
          of {{ formatCount(total) }}
        </template>
      </span>
      <div class="cr-virt-pager-btns">
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          :disabled="offset <= 0"
          data-testid="events-prev-btn"
          @click="emit('page', Math.max(0, offset - limit), limit)"
        >
          Previous
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          :disabled="offset + limit >= total"
          data-testid="events-next-btn"
          @click="emit('page', offset + limit, limit)"
        >
          Next
        </button>
      </div>
    </div>
  </section>
</template>
