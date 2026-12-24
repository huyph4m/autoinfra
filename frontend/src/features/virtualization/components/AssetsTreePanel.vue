<script setup lang="ts">
import { computed, useId } from 'vue'
import { ShellIcon, StatusBadge, TreeView, type TreeNodeData } from '../../../shell'
import type { AssetTreeNodeView } from '../types'

const props = withDefaults(
  defineProps<{
    nodes: TreeNodeData[]
    rawNodes: readonly AssetTreeNodeView[]
    selectedId?: string
    expandedIds: string[]
    simulated?: boolean
    loadingHostId?: string | null
    title?: string
  }>(),
  {
    selectedId: '',
    simulated: false,
    loadingHostId: null,
    title: 'Assets',
  },
)

const emit = defineEmits<{
  select: [id: string]
  clear: []
  'update:expandedIds': [ids: string[]]
}>()

const headingId = `cr-virt-tree-h-${useId()}`

const anySimulated = computed(
  () => props.simulated || (props.rawNodes.length > 0 && props.rawNodes.every((n) => n.simulated)),
)
</script>

<template>
  <section
    class="cr-card cr-virt-panel"
    :aria-labelledby="headingId"
    data-testid="virt-assets-tree-panel"
  >
    <div class="cr-virt-panel-head">
      <div class="cr-virt-panel-title-wrap">
        <ShellIcon name="host" :size="16" />
        <h2 :id="headingId" class="cr-virt-panel-title">{{ title }}</h2>
        <StatusBadge
          v-if="anySimulated"
          status="simulated"
          label="Simulated"
          data-testid="virt-tree-simulated-badge"
        />
      </div>
      <button
        v-if="selectedId"
        type="button"
        class="cr-btn cr-btn-sm"
        data-testid="virt-tree-clear-btn"
        @click="emit('clear')"
      >
        All assets
      </button>
    </div>

    <p v-if="nodes.length === 0" class="cr-virt-empty-note" data-testid="virt-tree-empty">
      No virtualization hierarchy nodes available.
    </p>

    <div v-else class="cr-virt-tree-scroll">
      <TreeView
        :nodes="nodes"
        label="Virtualization assets"
        :selected-id="selectedId || null"
        :expanded-ids="expandedIds"
        @select="emit('select', $event)"
        @update:expanded-ids="emit('update:expandedIds', $event)"
      />
      <p
        v-if="loadingHostId"
        class="cr-virt-subtle-note"
        data-testid="virt-tree-loading-vms"
      >
        Loading VMs on selected host…
      </p>
    </div>
  </section>
</template>
