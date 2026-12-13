<script setup lang="ts">
import { useId } from 'vue'
import { ShellIcon, StatusBadge } from '../../../shell'
import { formatCount, formatMemoryMb, formatUtcTimestamp } from '../formatters'
import type { AssetSummaryRollupView, PlatformTypeSummaryView } from '../types'

withDefaults(
  defineProps<{
    overall: AssetSummaryRollupView | null
    byPlatformType: readonly PlatformTypeSummaryView[]
    hasData: boolean
    simulated?: boolean
  }>(),
  {
    simulated: false,
  },
)

const headingId = `cr-virt-summary-h-${useId()}`
</script>

<template>
  <section
    class="cr-card cr-virt-panel"
    :aria-labelledby="headingId"
    data-testid="virt-asset-summary-panel"
  >
    <div class="cr-virt-panel-head">
      <div class="cr-virt-panel-title-wrap">
        <ShellIcon name="datastore" :size="16" />
        <h2 :id="headingId" class="cr-virt-panel-title">Asset summary</h2>
        <StatusBadge
          v-if="simulated"
          status="info"
          tone="info"
          label="Simulated"
          :dot="false"
          data-testid="virt-summary-simulated-badge"
        />
      </div>
    </div>

    <p v-if="!overall || !hasData" class="cr-virt-empty-note" data-testid="asset-summary-no-data">
      No asset snapshot figures recorded yet for the active scope.
    </p>

    <div v-else class="cr-virt-summary-groups">
      <div class="cr-virt-summary-group" data-testid="asset-summary-overall">
        <h3 class="cr-virt-summary-group-title">Overall</h3>
        <dl class="cr-virt-dl">
          <div class="cr-virt-dl-row">
            <dt>Platforms</dt>
            <dd data-testid="overall-platforms">{{ formatCount(overall.platform_count) }}</dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>vCenters</dt>
            <dd data-testid="overall-vcenters">{{ formatCount(overall.vcenter_count) }}</dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>Clusters</dt>
            <dd data-testid="overall-clusters">{{ formatCount(overall.cluster_count) }}</dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>Resource pools</dt>
            <dd data-testid="overall-resource-pools">
              {{ formatCount(overall.resource_pool_count) }}
            </dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>ESXi hosts</dt>
            <dd data-testid="overall-hosts">
              {{ formatCount(overall.host_count) }}
              <span class="cr-virt-dl-sub">
                ({{ formatCount(overall.clustered_host_count) }} clustered ·
                {{ formatCount(overall.standalone_host_count) }} standalone)
              </span>
            </dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>VMs (running / total)</dt>
            <dd data-testid="overall-vms">
              {{ formatCount(overall.running_vm_count) }} running /
              {{ formatCount(overall.vm_count) }}
            </dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>Physical CPU cores</dt>
            <dd data-testid="overall-cores">{{ formatCount(overall.physical_cores) }}</dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>Total RAM</dt>
            <dd data-testid="overall-ram">{{ formatMemoryMb(overall.memory_capacity_mb) }}</dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>Datastores</dt>
            <dd data-testid="overall-datastores">{{ formatCount(overall.datastore_count) }}</dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>Last poll</dt>
            <dd data-testid="overall-last-poll">{{ formatUtcTimestamp(overall.last_poll_at) }}</dd>
          </div>
        </dl>
      </div>

      <div
        v-for="group in byPlatformType"
        :key="group.kind"
        class="cr-virt-summary-group"
        :data-testid="`asset-summary-type-${group.kind}`"
      >
        <div class="cr-virt-summary-type-head">
          <h3 class="cr-virt-summary-group-title">{{ group.label }}</h3>
          <StatusBadge
            v-if="group.simulated"
            status="info"
            tone="info"
            label="Simulated"
            :dot="false"
            :data-testid="`asset-summary-type-simulated-${group.kind}`"
          />
        </div>
        <dl class="cr-virt-dl">
          <div class="cr-virt-dl-row">
            <dt>{{ group.kind === 'vcenter' ? 'vCenters' : 'Simulated platforms' }}</dt>
            <dd :data-testid="`type-${group.kind}-platforms`">
              {{
                formatCount(
                  group.kind === 'vcenter'
                    ? group.summary.vcenter_count
                    : group.summary.simulated_count,
                )
              }}
            </dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>Clusters</dt>
            <dd :data-testid="`type-${group.kind}-clusters`">
              {{ formatCount(group.summary.cluster_count) }}
            </dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>Resource pools</dt>
            <dd :data-testid="`type-${group.kind}-resource-pools`">
              {{ formatCount(group.summary.resource_pool_count) }}
            </dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>ESXi hosts</dt>
            <dd :data-testid="`type-${group.kind}-hosts`">
              {{ formatCount(group.summary.host_count) }}
              <span class="cr-virt-dl-sub">
                ({{ formatCount(group.summary.clustered_host_count) }} clustered ·
                {{ formatCount(group.summary.standalone_host_count) }} standalone)
              </span>
            </dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>VMs (running / total)</dt>
            <dd :data-testid="`type-${group.kind}-vms`">
              {{ formatCount(group.summary.running_vm_count) }} running /
              {{ formatCount(group.summary.vm_count) }}
            </dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>Physical CPU cores</dt>
            <dd :data-testid="`type-${group.kind}-cores`">
              {{ formatCount(group.summary.physical_cores) }}
            </dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>Total RAM</dt>
            <dd :data-testid="`type-${group.kind}-ram`">
              {{ formatMemoryMb(group.summary.memory_capacity_mb) }}
            </dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>Datastores</dt>
            <dd :data-testid="`type-${group.kind}-datastores`">
              {{ formatCount(group.summary.datastore_count) }}
            </dd>
          </div>
          <div class="cr-virt-dl-row">
            <dt>Last poll</dt>
            <dd :data-testid="`type-${group.kind}-last-poll`">
              {{ formatUtcTimestamp(group.summary.last_poll_at) }}
            </dd>
          </div>
        </dl>
      </div>
    </div>
  </section>
</template>
