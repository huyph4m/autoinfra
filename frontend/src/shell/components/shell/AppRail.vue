<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { t } from '../../i18n/strings'
import type { RailGroup, RailItem } from '../../navigation/rail'
import Icon from '../Icon.vue'

/** Rail v2 (§6.2): grouped, permission-filtered, collapsible groups, persisted collapse. */
const props = defineProps<{
  groups: readonly RailGroup[]
  active: RailItem | null
  collapsed: boolean
}>()

const emit = defineEmits<{ 'toggle-collapsed': [] }>()

const GROUPS_KEY = 'cyberrange.rail.groups'

function readCollapsedGroups(): string[] {
  try {
    const parsed = JSON.parse(window.localStorage.getItem(GROUPS_KEY) ?? '[]') as unknown
    return Array.isArray(parsed) ? parsed.filter((v): v is string => typeof v === 'string') : []
  } catch {
    return []
  }
}

const collapsedGroups = ref<string[]>(typeof window === 'undefined' ? [] : readCollapsedGroups())

function toggleGroup(id: string) {
  const next = collapsedGroups.value.includes(id)
    ? collapsedGroups.value.filter((g) => g !== id)
    : [...collapsedGroups.value, id]
  collapsedGroups.value = next
  try {
    window.localStorage.setItem(GROUPS_KEY, JSON.stringify(next))
  } catch {
    /* restricted storage */
  }
}

function visibleItems(group: RailGroup): RailItem[] {
  if (props.collapsed || !collapsedGroups.value.includes(group.id)) return group.items
  return group.items.filter((item) => item.id === props.active?.id)
}

const toggleLabel = computed(() => (props.collapsed ? t('nav.expand') : t('nav.collapse')))
</script>

<template>
  <nav class="cr-rail" :aria-label="t('nav.primaryLabel')" data-testid="nav-rail">
    <div class="cr-rail-nav">
      <div
        v-for="group in props.groups"
        :key="group.id"
        class="cr-nav-group"
        :data-testid="`nav-group-${group.id}`"
      >
        <template v-if="group.label">
          <div v-if="props.collapsed" class="cr-nav-group-divider" aria-hidden="true" />
          <button
            v-else
            type="button"
            class="cr-nav-group-label"
            :aria-expanded="!collapsedGroups.includes(group.id)"
            :aria-controls="`cr-rail-group-${group.id}`"
            :data-testid="`nav-group-toggle-${group.id}`"
            @click="toggleGroup(group.id)"
          >
            {{ group.label }}
          </button>
        </template>
        <div :id="`cr-rail-group-${group.id}`" class="cr-nav-group-items">
          <RouterLink
            v-for="item in visibleItems(group)"
            :key="item.id"
            :to="item.to"
            class="cr-nav-link"
            :class="{ active: props.active?.id === item.id }"
            :aria-current="props.active?.id === item.id ? 'page' : undefined"
            :title="props.collapsed ? item.label : undefined"
            :aria-label="props.collapsed ? item.label : undefined"
            :data-testid="`nav-item-${item.id}`"
          >
            <Icon :name="item.icon" :size="20" fallback="overview" />
            <span v-if="!props.collapsed" class="cr-nav-label">{{ item.label }}</span>
            <span v-if="item.badge" class="cr-nav-badge">{{ item.badge }}</span>
          </RouterLink>
        </div>
      </div>
    </div>
    <div class="cr-rail-footer">
      <button
        type="button"
        class="cr-rail-toggle"
        :aria-label="toggleLabel"
        :aria-expanded="!props.collapsed"
        data-testid="nav-rail-toggle"
        @click="emit('toggle-collapsed')"
      >
        <Icon :name="props.collapsed ? 'panel-right' : 'panel-left'" :size="20" />
        <span v-if="!props.collapsed" class="cr-rail-toggle-label" aria-hidden="true">Collapse</span>
      </button>
    </div>
  </nav>
</template>
