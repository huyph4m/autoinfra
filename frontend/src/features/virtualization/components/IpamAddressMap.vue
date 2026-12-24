<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { Panel, StatusBadge, formatClock, formatStatusSentence } from '../../../shell'
import type { IpamAddressView, IpamSubnetView } from '../ipamTypes'

/**
 * Address map (export 10, §8.9 IpRangeBar): every address of the selected subnet as a cell whose
 * colour and accessible name carry its status — used (viz-2 teal), reserved (viz-5), transient
 * (viz-3), conflict (danger), network/broadcast, available. Arrow keys move between cells; the
 * Addresses tab is the table alternative.
 */
const props = defineProps<{
  subnet: IpamSubnetView | null
  addresses: readonly IpamAddressView[]
  loading: boolean
  simulated: boolean
}>()

type CellStatus = 'used' | 'reserved' | 'transient' | 'conflict' | 'network' | 'available'

const MAX_CELLS = 256
const COLUMNS = 16

function ipToInt(ip: string): number | null {
  const parts = ip.split('.').map((p) => Number(p))
  if (parts.length !== 4 || parts.some((p) => !Number.isInteger(p) || p < 0 || p > 255)) return null
  return ((parts[0] << 24) >>> 0) + (parts[1] << 16) + (parts[2] << 8) + parts[3]
}

function intToIp(n: number): string {
  return [(n >>> 24) & 255, (n >>> 16) & 255, (n >>> 8) & 255, n & 255].join('.')
}

const byIp = computed(() => new Map(props.addresses.map((a) => [a.ip, a])))

const cells = computed(() => {
  const cidr = props.subnet?.cidr ?? ''
  const [base, prefixRaw] = cidr.split('/')
  const prefix = Number(prefixRaw)
  const network = ipToInt(base ?? '')
  if (network === null || !Number.isInteger(prefix) || prefix < 16 || prefix > 32) return []
  const size = 2 ** (32 - prefix)
  const count = Math.min(size, MAX_CELLS)
  const out: { ip: string; status: CellStatus; address: IpamAddressView | null }[] = []
  for (let i = 0; i < count; i += 1) {
    const ip = intToIp(network + i)
    const address = byIp.value.get(ip) ?? null
    let status: CellStatus = 'available'
    if (prefix <= 30 && (i === 0 || i === size - 1)) status = 'network'
    if (address && ['used', 'reserved', 'transient', 'conflict'].includes(address.status)) {
      status = address.status as CellStatus
    }
    out.push({ ip, status, address })
  }
  return out
})

const truncated = computed(() => {
  const prefix = Number((props.subnet?.cidr ?? '').split('/')[1])
  return Number.isInteger(prefix) && 2 ** (32 - prefix) > MAX_CELLS
})

const LEGEND: { status: CellStatus; label: string }[] = [
  { status: 'used', label: 'Used' },
  { status: 'reserved', label: 'Reserved' },
  { status: 'transient', label: 'Transient' },
  { status: 'conflict', label: 'Conflict' },
  { status: 'network', label: 'Network · broadcast' },
  { status: 'available', label: 'Available' },
]

const counts = computed(() => {
  const c: Record<CellStatus, number> = { used: 0, reserved: 0, transient: 0, conflict: 0, network: 0, available: 0 }
  for (const cell of cells.value) c[cell.status] += 1
  return c
})

const activeIndex = ref(0)
const cellEls = ref<HTMLElement[]>([])

watch(
  () => [props.subnet?.id, props.addresses.length] as const,
  () => {
    const firstUsed = cells.value.findIndex((c) => c.status === 'used')
    activeIndex.value = firstUsed >= 0 ? firstUsed : 0
  },
  { immediate: true },
)

const selected = computed(() => cells.value[activeIndex.value] ?? null)

async function move(delta: number) {
  const next = Math.min(cells.value.length - 1, Math.max(0, activeIndex.value + delta))
  activeIndex.value = next
  await nextTick()
  cellEls.value[next]?.focus()
}

function onKeydown(event: KeyboardEvent) {
  const map: Record<string, number> = {
    ArrowRight: 1,
    ArrowLeft: -1,
    ArrowDown: COLUMNS,
    ArrowUp: -COLUMNS,
  }
  if (event.key in map) {
    event.preventDefault()
    void move(map[event.key])
  } else if (event.key === 'Home') {
    event.preventDefault()
    void move(-activeIndex.value)
  } else if (event.key === 'End') {
    event.preventDefault()
    void move(cells.value.length - 1 - activeIndex.value)
  }
}

function statusLabel(status: CellStatus): string {
  return status === 'network' ? 'Network or broadcast' : formatStatusSentence(status)
}

const title = computed(() => (props.subnet ? `${props.subnet.cidr} · address map` : 'Address map'))
const lastSeen = computed(() => {
  const latest = props.addresses.reduce<string | null>((acc, a) => (!acc || a.last_seen_at > acc ? a.last_seen_at : acc), null)
  return latest ? formatClock(latest) : null
})
</script>

<template>
  <Panel :title="title" test-id="ipam-address-map">
    <template #actions>
      <span v-if="lastSeen" class="cr-live"><span class="cr-live-dot" aria-hidden="true" />Last seen {{ lastSeen }}</span>
    </template>
    <p v-if="!props.subnet" class="cr-ipam-muted">Select a subnet to see its addresses.</p>
    <p v-else-if="cells.length === 0" class="cr-ipam-muted">
      The address map supports IPv4 subnets from /16 to /32.
    </p>
    <div v-else class="cr-ipam-map-layout">
      <div>
        <div
          class="cr-ipam-map"
          :class="{ 'is-sim': props.simulated }"
          role="group"
          :aria-label="`Addresses in ${props.subnet.cidr}. Use the arrow keys to move between addresses.`"
          @keydown="onKeydown"
        >
          <button
            v-for="(cell, i) in cells"
            :key="cell.ip"
            :ref="(el) => { if (el) cellEls[i] = el as HTMLElement }"
            type="button"
            class="cr-ipam-cell"
            :class="[`is-${cell.status}`, { 'is-active': i === activeIndex }]"
            :tabindex="i === activeIndex ? 0 : -1"
            :aria-label="`${cell.ip} ${statusLabel(cell.status)}`"
            :aria-pressed="i === activeIndex"
            @click="activeIndex = i"
          />
        </div>
        <p v-if="truncated" class="cr-ipam-muted cr-ipam-map-note">Showing the first {{ cells.length }} addresses. Use Addresses for the full list.</p>
      </div>
      <div class="cr-ipam-map-side">
        <ul class="cr-ipam-legend">
          <li v-for="l in LEGEND" :key="l.status">
            <span class="cr-ipam-swatch" :class="`is-${l.status}`" aria-hidden="true" />
            <span>{{ l.label }}</span>
            <span class="cr-num">{{ counts[l.status] }}</span>
          </li>
        </ul>
        <div v-if="selected" class="cr-ipam-selected" aria-live="polite">
          <p class="cr-ipam-selected-head">
            <span class="cr-mono">{{ selected.ip }}</span>
            <StatusBadge
              :status="selected.status === 'network' ? 'neutral' : selected.status"
              :label="statusLabel(selected.status)"
            />
          </p>
          <dl class="cr-property-grid">
            <dt>VM</dt>
            <dd>{{ selected.address?.asset_name ?? selected.address?.hostname ?? '—' }}</dd>
            <dt>Range</dt>
            <dd>
              <RouterLink
                v-if="selected.address?.instance_id"
                :to="`/instances/${encodeURIComponent(selected.address.instance_id)}`"
                class="cr-object-link"
              >{{ selected.address.instance_id }}</RouterLink>
              <span v-else>—</span>
            </dd>
            <dt>MAC</dt>
            <dd class="cr-mono">{{ selected.address?.mac_address ?? '—' }}</dd>
            <dt>Source</dt>
            <dd>
              <template v-if="selected.address">
                {{ selected.address.asset_kind ? `${props.simulated ? 'simulated' : 'collector'} poll` : 'recorded' }} ·
                {{ formatClock(selected.address.last_seen_at) }}
              </template>
              <template v-else>not tracked</template>
            </dd>
          </dl>
        </div>
      </div>
    </div>
  </Panel>
</template>
