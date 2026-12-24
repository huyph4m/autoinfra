<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
import {
  EmptyState,
  ErrorBanner,
  Icon,
  LoadingState,
  ModalDialog,
  OverflowMenu,
  StatusBadge,
  formatClock,
  useConfirm,
  useToasts,
} from '../../../shell'
import type { BadgeTone, OverflowAction } from '../../../shell'
import IpamAddressMap from './IpamAddressMap.vue'
import { formatUtcTimestamp } from '../formatters'
import {
  autoAssignUserIpRanges,
  calculateSubnetPlan,
  createIpamSubnet,
  deleteIpamSubnet,
  fetchIpamAddresses,
  fetchIpamConflicts,
  fetchIpamSubnets,
  fetchIpamSummary,
  resolveIpamConflict,
  scanIpam,
  splitIpamSubnet,
  updateIpamAddress,
  updateIpamSubnet,
} from '../ipamApi'
import type {
  CalculatorResultView,
  ConflictResolutionAction,
  IpAddressStatus,
  IpamAddressView,
  IpamConflictView,
  IpamSubnetView,
  IpamSummaryView,
} from '../ipamTypes'

const props = withDefaults(
  defineProps<{
    platformId?: string | null
    isPlatformAdmin: boolean
    canManage: boolean
    activeTenant?: string | null
    initialSubnetId?: string | null
    /** Platform display names by id, for the Platform column and conflict claimants. */
    platformNames?: Readonly<Record<string, string>>
    /** Simulated platforms: their subnets' bars and map are hatched (§9.9 `sim`). */
    simulatedPlatformIds?: readonly string[]
  }>(),
  {
    platformId: null,
    activeTenant: null,
    initialSubnetId: null,
    platformNames: () => ({}),
    simulatedPlatformIds: () => [],
  },
)

const emit = defineEmits<{ 'open-conflicts': [count: number] }>()

type IpamSubTab = 'subnets' | 'tracker' | 'planner' | 'conflicts'

const uid = useId()
const findIpId = `cr-ipam-find-${uid}`
const subSearchId = `cr-ipam-sub-q-${uid}`
const subTagId = `cr-ipam-sub-tag-${uid}`
const addrStatusId = `cr-ipam-addr-st-${uid}`
const addrSubnetId = `cr-ipam-addr-sub-${uid}`
const calcCidrId = `cr-ipam-calc-cidr-${uid}`
const calcSplitId = `cr-ipam-calc-split-${uid}`

const { confirm } = useConfirm()
const toasts = useToasts()

const activeSubTab = ref<IpamSubTab>('subnets')
const loading = ref(false)
const scanning = ref(false)
const busy = ref(false)
const error = ref<{ code: string; message: string } | null>(null)

const summary = ref<IpamSummaryView | null>(null)
const subnets = ref<IpamSubnetView[]>([])
const addresses = ref<IpamAddressView[]>([])
const addressesTotal = ref(0)
const conflicts = ref<IpamConflictView[]>([])

// Global Find IP & filter state
const quickFindQuery = ref('')
const subnetSearch = ref('')
const subnetTagFilter = ref('')
const userRangesOnly = ref(false)
const addressStatusFilter = ref<IpAddressStatus | ''>('')
const addressSubnetFilter = ref<string>(props.initialSubnetId ?? '')
const conflictStatusFilter = ref<'open' | 'resolved' | 'ignored' | ''>('open')

// Subnet Calculator & Planner state
const calcCidr = ref('10.10.0.0/20')
const calcSplitPrefix = ref<string>('24')
const calcResult = ref<CalculatorResultView | null>(null)
const calcError = ref<string | null>(null)

// Create / Edit Subnet Modal
const subnetModalOpen = ref(false)
const editingSubnet = ref<IpamSubnetView | null>(null)
const formName = ref('')
const formCidr = ref('')
const formTenant = ref('')
const formSite = ref('mock-1')
const formPlane = ref('lab_data')
const formVlan = ref('')
const formSwitch = ref('')
const formPortgroup = ref('')
const formGateway = ref('')
const formAssignedUser = ref('')
const formTags = ref('')
const formDescription = ref('')
const formIsSupernet = ref(false)

// Split Subnet Modal
const splitModalOpen = ref(false)
const splitTargetSubnet = ref<IpamSubnetView | null>(null)
const splitPrefixInput = ref('24')
const splitNamePrefix = ref('')
const splitTagsInput = ref('')

// Auto-Assign User Ranges Modal
const autoAssignOpen = ref(false)
const autoUser = ref('')
const autoTenant = ref(props.activeTenant || 'acme')
const autoSite = ref('')
const autoTags = ref('')

// Edit IP Address Modal
const addrModalOpen = ref(false)
const editingAddress = ref<IpamAddressView | null>(null)
const addrFormStatus = ref<IpAddressStatus>('used')
const addrFormHostname = ref('')
const addrFormUser = ref('')
const addrFormTags = ref('')
const addrFormDesc = ref('')

// Resolve Conflict Modal
const resolveModalOpen = ref(false)
const resolvingConflict = ref<IpamConflictView | null>(null)
const resolveAction = ref<ConflictResolutionAction>('acknowledge')
const resolveNote = ref('')

function parseTagsCsv(raw: string): string[] {
  return raw
    .split(/[,\s]+/)
    .map((s) => s.trim().toLowerCase())
    .filter(Boolean)
}

async function loadAll() {
  loading.value = true
  error.value = null
  try {
    const [sumRes, subRes, addrRes, confRes] = await Promise.all([
      fetchIpamSummary({ platform_id: props.platformId }),
      fetchIpamSubnets({
        platform_id: props.platformId,
        q: subnetSearch.value || undefined,
        tag: subnetTagFilter.value || undefined,
        user_ranges_only: userRangesOnly.value,
      }),
      fetchIpamAddresses({
        platform_id: props.platformId,
        subnet_id: addressSubnetFilter.value || null,
        status: addressStatusFilter.value || null,
        q: quickFindQuery.value || undefined,
        limit: 100,
      }),
      fetchIpamConflicts({
        platform_id: props.platformId,
        status: conflictStatusFilter.value || null,
      }),
    ])
    summary.value = sumRes
    emit('open-conflicts', sumRes.open_conflicts)
    subnets.value = subRes.items
    addresses.value = addrRes.items
    addressesTotal.value = addrRes.total
    conflicts.value = confRes.items
  } catch (err: unknown) {
    error.value = {
      code: 'ipam_load_failed',
      message: err instanceof Error ? err.message : 'Failed to load IPAM data.',
    }
  } finally {
    loading.value = false
  }
}

async function onScanNow() {
  scanning.value = true
  error.value = null
  try {
    const run = await scanIpam(props.platformId)
    toasts.success(
      `IPAM scan completed: ${run.ips_scanned} IPs across ${run.platforms_scanned} platform(s), ${run.conflicts_detected} conflict(s).`,
    )
    await loadAll()
  } catch (err: unknown) {
    toasts.fromError(err, 'IPAM scan failed.')
  } finally {
    scanning.value = false
  }
}

async function onQuickFind() {
  activeSubTab.value = 'tracker'
  await loadAll()
}

function openCreateSubnetModal(prefillCidr = '') {
  editingSubnet.value = null
  formName.value = prefillCidr ? `Range ${prefillCidr}` : ''
  formCidr.value = prefillCidr
  formTenant.value = props.activeTenant || 'acme'
  formSite.value = ''
  formPlane.value = 'lab_data'
  formVlan.value = ''
  formSwitch.value = ''
  formPortgroup.value = ''
  formGateway.value = ''
  formAssignedUser.value = ''
  formTags.value = ''
  formDescription.value = ''
  formIsSupernet.value = false
  subnetModalOpen.value = true
}

function openEditSubnetModal(sub: IpamSubnetView) {
  editingSubnet.value = sub
  formName.value = sub.name
  formCidr.value = sub.cidr
  formTenant.value = sub.tenant ?? ''
  formSite.value = sub.site ?? ''
  formPlane.value = sub.plane ?? ''
  formVlan.value = sub.vlan_id !== null ? String(sub.vlan_id) : ''
  formSwitch.value = sub.switch_name ?? ''
  formPortgroup.value = sub.portgroup_name ?? ''
  formGateway.value = sub.gateway ?? ''
  formAssignedUser.value = sub.assigned_user ?? ''
  formTags.value = sub.tags.join(', ')
  formDescription.value = sub.description
  formIsSupernet.value = sub.is_supernet
  subnetModalOpen.value = true
}

async function onSubmitSubnet() {
  busy.value = true
  try {
    const vlanRaw = String(formVlan.value ?? '').trim()
    const vlanParsed = vlanRaw ? Number(vlanRaw) : null
    const tags = parseTagsCsv(formTags.value)
    if (editingSubnet.value) {
      await updateIpamSubnet(editingSubnet.value.id, {
        name: formName.value.trim(),
        description: formDescription.value.trim(),
        tenant: formTenant.value.trim() || null,
        site: formSite.value.trim() || null,
        plane: formPlane.value || null,
        vlan_id: vlanParsed !== null && Number.isFinite(vlanParsed) ? vlanParsed : null,
        switch_name: formSwitch.value.trim() || null,
        portgroup_name: formPortgroup.value.trim() || null,
        gateway: formGateway.value.trim() || null,
        assigned_user: formAssignedUser.value.trim() || null,
        tags,
      })
      toasts.success(`Updated subnet ${editingSubnet.value.cidr}.`)
    } else {
      await createIpamSubnet({
        name: formName.value.trim(),
        cidr: formCidr.value.trim(),
        tenant: formTenant.value.trim() || null,
        is_supernet: formIsSupernet.value,
        site: formSite.value.trim() || null,
        platform_id: props.platformId || null,
        plane: formPlane.value || null,
        vlan_id: vlanParsed !== null && Number.isFinite(vlanParsed) ? vlanParsed : null,
        switch_name: formSwitch.value.trim() || null,
        portgroup_name: formPortgroup.value.trim() || null,
        gateway: formGateway.value.trim() || null,
        assigned_user: formAssignedUser.value.trim() || null,
        tags,
        description: formDescription.value.trim(),
      })
      toasts.success(`Created IPAM range ${formCidr.value.trim()}.`)
    }
    subnetModalOpen.value = false
    await loadAll()
  } catch (err: unknown) {
    toasts.fromError(err, 'Failed to save IPAM subnet.')
  } finally {
    busy.value = false
  }
}

async function onDeleteSubnet(sub: IpamSubnetView) {
  const decision = await confirm({
    title: `Delete IPAM subnet "${sub.name}" (${sub.cidr})?`,
    message:
      'Deleting a user-assigned IP range removes it from provisioning. Subnets currently held by live reservations cannot be deleted.',
    confirmLabel: 'Delete Subnet',
    tone: 'danger',
  })
  if (!decision.confirmed) return
  busy.value = true
  try {
    await deleteIpamSubnet(sub.id)
    toasts.success(`Deleted subnet ${sub.cidr}.`)
    await loadAll()
  } catch (err: unknown) {
    toasts.fromError(err, 'Could not delete subnet.')
  } finally {
    busy.value = false
  }
}

function openSplitModal(sub: IpamSubnetView) {
  splitTargetSubnet.value = sub
  const curPrefix = Number(sub.cidr.split('/')[1] ?? '24')
  splitPrefixInput.value = String(Math.min(30, curPrefix + 1))
  splitNamePrefix.value = sub.name
  splitTagsInput.value = sub.tags.join(', ')
  splitModalOpen.value = true
}

async function onSubmitSplit() {
  if (!splitTargetSubnet.value) return
  busy.value = true
  try {
    const res = await splitIpamSubnet(splitTargetSubnet.value.id, {
      target_prefix: Number(splitPrefixInput.value),
      name_prefix: splitNamePrefix.value.trim() || undefined,
      tags: parseTagsCsv(splitTagsInput.value),
    })
    toasts.success(`Split ${splitTargetSubnet.value.cidr} into ${res.total} child subnets.`)
    splitModalOpen.value = false
    await loadAll()
  } catch (err: unknown) {
    toasts.fromError(err, 'Failed to split subnet.')
  } finally {
    busy.value = false
  }
}

async function onSubmitAutoAssign() {
  busy.value = true
  try {
    const res = await autoAssignUserIpRanges({
      user: autoUser.value.trim(),
      tenant: autoTenant.value.trim(),
      site: autoSite.value.trim() || null,
      tags: parseTagsCsv(autoTags.value),
    })
    toasts.success(
      `Assigned ${res.total} tagged IP range(s) to ${autoUser.value.trim()}.`,
    )
    autoAssignOpen.value = false
    autoUser.value = ''
    autoTags.value = ''
    await loadAll()
  } catch (err: unknown) {
    toasts.fromError(err, 'Failed to auto-assign user IP ranges.')
  } finally {
    busy.value = false
  }
}

async function onRunCalculator() {
  calcError.value = null
  try {
    const spRaw = String(calcSplitPrefix.value ?? '').trim()
    const sp = spRaw ? Number(spRaw) : null
    calcResult.value = await calculateSubnetPlan({
      cidr: calcCidr.value.trim(),
      split_prefix: sp !== null && Number.isFinite(sp) ? sp : null,
    })
  } catch (err: unknown) {
    calcResult.value = null
    calcError.value = err instanceof Error ? err.message : 'Invalid CIDR calculation.'
  }
}

function openEditAddressModal(addr: IpamAddressView) {
  editingAddress.value = addr
  addrFormStatus.value = (addr.status as IpAddressStatus) || 'used'
  addrFormHostname.value = addr.hostname ?? ''
  addrFormUser.value = addr.assigned_user ?? ''
  addrFormTags.value = addr.tags.join(', ')
  addrFormDesc.value = addr.description
  addrModalOpen.value = true
}

async function onSubmitAddress() {
  if (!editingAddress.value) return
  busy.value = true
  try {
    await updateIpamAddress(editingAddress.value.id, {
      status: addrFormStatus.value,
      hostname: addrFormHostname.value.trim() || null,
      assigned_user: addrFormUser.value.trim() || null,
      tags: parseTagsCsv(addrFormTags.value),
      description: addrFormDesc.value.trim(),
    })
    toasts.success(`Updated IP ${editingAddress.value.ip}.`)
    addrModalOpen.value = false
    await loadAll()
  } catch (err: unknown) {
    toasts.fromError(err, 'Failed to update IP address.')
  } finally {
    busy.value = false
  }
}

function openResolveConflictModal(conf: IpamConflictView) {
  resolvingConflict.value = conf
  resolveAction.value = 'acknowledge'
  resolveNote.value = ''
  resolveModalOpen.value = true
}

async function onSubmitResolveConflict() {
  if (!resolvingConflict.value) return
  busy.value = true
  try {
    await resolveIpamConflict(resolvingConflict.value.id, {
      action: resolveAction.value,
      note: resolveNote.value.trim(),
    })
    toasts.success(`Conflict on ${resolvingConflict.value.ip} resolved.`)
    resolveModalOpen.value = false
    await loadAll()
  } catch (err: unknown) {
    toasts.fromError(err, 'Failed to resolve conflict.')
  } finally {
    busy.value = false
  }
}

// Direction C (export 10): selected subnet drives the address map and the holds list.
const selectedSubnetId = ref<string | null>(props.initialSubnetId)
const selectedSubnet = computed(() => subnets.value.find((s) => s.id === selectedSubnetId.value) ?? null)
const mapAddresses = ref<IpamAddressView[]>([])
const mapLoading = ref(false)
const MAP_PAGE = 200

function selectSubnet(id: string) {
  selectedSubnetId.value = id
}

async function loadMap(id: string | null) {
  if (!id) {
    mapAddresses.value = []
    return
  }
  mapLoading.value = true
  try {
    const first = await fetchIpamAddresses({ platform_id: props.platformId, subnet_id: id, limit: MAP_PAGE })
    let items = first.items
    if (first.total > MAP_PAGE) {
      const second = await fetchIpamAddresses({
        platform_id: props.platformId,
        subnet_id: id,
        limit: MAP_PAGE,
        offset: MAP_PAGE,
      })
      items = [...items, ...second.items]
    }
    if (selectedSubnetId.value === id) mapAddresses.value = items
  } catch (err: unknown) {
    toasts.fromError(err, 'Failed to load the address map.')
  } finally {
    mapLoading.value = false
  }
}

watch(subnets, (list) => {
  if (list.some((s) => s.id === selectedSubnetId.value)) {
    void loadMap(selectedSubnetId.value)
    return
  }
  const preferred =
    list.find((s) => !s.is_supernet && s.utilization.used > 0) ?? list.find((s) => !s.is_supernet) ?? list[0]
  selectedSubnetId.value = preferred?.id ?? null
})

watch(selectedSubnetId, (id) => {
  void loadMap(id)
})

const openConflicts = computed(() => conflicts.value.filter((c) => c.status === 'open'))

const holds = computed(() =>
  mapAddresses.value
    .filter((a) => a.status === 'reserved' || a.status === 'transient')
    .slice(0, 6)
    .map((a) => ({
      key: a.id,
      what: a.ip,
      who: a.reservation_id ?? a.assigned_user ?? a.hostname ?? a.description ?? '',
      status: a.status,
      label: a.status === 'reserved' ? 'Reserved' : 'Transient',
    })),
)

function isSimulatedSubnet(sub: IpamSubnetView): boolean {
  return Boolean(sub.platform_id && props.simulatedPlatformIds.includes(sub.platform_id))
}

type Segment = 'used' | 'reserved' | 'transient' | 'conflict'

function segPct(sub: IpamSubnetView, seg: Segment): string {
  const total = sub.utilization.usable_total
  if (!total) return '0%'
  return `${Math.min(100, (sub.utilization[seg] / total) * 100).toFixed(2)}%`
}

function utilLabel(sub: IpamSubnetView): string {
  const u = sub.utilization
  const sim = isSimulatedSubnet(sub) ? ' Simulated platform.' : ''
  return `${u.utilization_percent}% utilised: ${u.used} used, ${u.reserved} reserved, ${u.transient} transient, ${u.conflict} in conflict, ${u.available} available of ${u.usable_total} usable.${sim}`
}

const PLANE_LABELS: Record<string, string> = {
  management: 'Management',
  control: 'Control',
  lab_data: 'Lab data',
  access: 'Access',
  evidence: 'Evidence',
}

function planeLabel(plane: string | null): string {
  if (!plane) return '—'
  return PLANE_LABELS[plane] ?? plane
}

function subnetStatus(sub: IpamSubnetView): { status: string; tone?: BadgeTone; label: string } {
  if (sub.utilization.conflict > 0) return { status: 'conflict', label: 'Conflict' }
  if (sub.assigned_user) return { status: 'reserved', label: 'Assigned' }
  if (sub.utilization.threshold_status === 'critical') return { status: 'critical', tone: 'danger', label: 'Critical' }
  if (sub.utilization.threshold_status === 'warning') return { status: 'warning', label: 'Warning' }
  return { status: 'healthy', label: 'Healthy' }
}

function subnetActions(sub: IpamSubnetView): OverflowAction[] {
  const actions: OverflowAction[] = [{ id: 'addresses', label: 'Show addresses', icon: 'list' }]
  if (props.canManage) {
    actions.push({ id: 'edit', label: 'Tag or edit…', icon: 'edit', testId: `ipam-edit-subnet-${sub.cidr}` })
    if (!sub.assigned_user) {
      actions.push({ id: 'split', label: 'Split…', icon: 'split', testId: `ipam-split-subnet-${sub.cidr}` })
    }
    actions.push({ id: 'delete', label: 'Delete subnet…', icon: 'trash', danger: true, disabled: busy.value })
  }
  return actions
}

function onSubnetAction(sub: IpamSubnetView, id: string) {
  if (id === 'addresses') inspectSubnetAddresses(sub.id)
  else if (id === 'edit') openEditSubnetModal(sub)
  else if (id === 'split') openSplitModal(sub)
  else if (id === 'delete') void onDeleteSubnet(sub)
}

function inspectSubnetAddresses(subnetId: string) {
  addressSubnetFilter.value = subnetId
  activeSubTab.value = 'tracker'
  void loadAll()
}

watch(
  () => props.initialSubnetId,
  (nextId) => {
    if (nextId) {
      inspectSubnetAddresses(nextId)
    }
  },
)

watch(
  () => props.platformId,
  () => {
    void loadAll()
  },
)

onMounted(() => {
  void loadAll()
  void onRunCalculator()
})

const openConflictCount = computed(() => summary.value?.open_conflicts ?? 0)
</script>

<template>
  <div class="cr-ipam-root" data-testid="ipam-workspace-panel">
    <!-- Sub-tabs on the left, verbs on the right (Direction C command row) -->
    <div class="cr-ipam-commandrow">
      <div class="cr-ipam-subtabs" role="tablist" aria-label="IPAM views">
        <button
          type="button"
          role="tab"
          class="cr-subtab-btn"
          :class="{ 'is-active': activeSubTab === 'subnets' }"
          :aria-selected="activeSubTab === 'subnets'"
          :tabindex="activeSubTab === 'subnets' ? 0 : -1"
          data-testid="ipam-tab-subnets"
          @click="activeSubTab = 'subnets'"
        >
          Subnets <span class="cr-subtab-count">{{ subnets.length }}</span>
        </button>
        <button
          type="button"
          role="tab"
          class="cr-subtab-btn"
          :class="{ 'is-active': activeSubTab === 'tracker' }"
          :aria-selected="activeSubTab === 'tracker'"
          :tabindex="activeSubTab === 'tracker' ? 0 : -1"
          data-testid="ipam-tab-tracker"
          @click="activeSubTab = 'tracker'"
        >
          Addresses <span class="cr-subtab-count">{{ addressesTotal }}</span>
        </button>
        <button
          type="button"
          role="tab"
          class="cr-subtab-btn"
          :class="{ 'is-active': activeSubTab === 'planner' }"
          :aria-selected="activeSubTab === 'planner'"
          :tabindex="activeSubTab === 'planner' ? 0 : -1"
          data-testid="ipam-tab-planner"
          @click="activeSubTab = 'planner'"
        >
          Planner
        </button>
        <button
          type="button"
          role="tab"
          class="cr-subtab-btn"
          :class="{ 'is-active': activeSubTab === 'conflicts' }"
          :aria-selected="activeSubTab === 'conflicts'"
          :tabindex="activeSubTab === 'conflicts' ? 0 : -1"
          data-testid="ipam-tab-conflicts"
          @click="activeSubTab = 'conflicts'"
        >
          Conflicts
          <span class="cr-subtab-count" :class="{ 'is-alert': openConflictCount > 0 }">{{ openConflictCount }}</span>
        </button>
      </div>

      <div class="cr-ipam-verbs" role="toolbar" aria-label="IPAM actions">
        <button
          v-if="canManage"
          type="button"
          class="cr-btn cr-btn-ghost"
          data-testid="ipam-create-subnet-btn"
          @click="openCreateSubnetModal()"
        >
          <Icon name="plus" :size="16" />
          New subnet
        </button>
        <button
          v-if="canManage && selectedSubnet && !selectedSubnet.assigned_user"
          type="button"
          class="cr-btn cr-btn-ghost"
          data-testid="ipam-split-selected-btn"
          @click="openSplitModal(selectedSubnet)"
        >
          <Icon name="split" :size="16" />
          Split
        </button>
        <button
          v-if="canManage"
          type="button"
          class="cr-btn cr-btn-ghost"
          data-testid="ipam-auto-assign-btn"
          @click="autoAssignOpen = true"
        >
          <Icon name="wand" :size="16" />
          Auto-assign
        </button>
        <button
          v-if="canManage"
          type="button"
          class="cr-btn cr-btn-ghost"
          :disabled="scanning"
          data-testid="ipam-scan-btn"
          @click="onScanNow"
        >
          <Icon name="scan" :size="16" :spin="scanning" />
          {{ scanning ? 'Scanning…' : 'Scan now' }}
        </button>
      </div>
    </div>

    <!-- Find + compact summary (replaces KPI tiles; numbers keep their hooks) -->
    <div class="cr-ipam-summary-row">
      <form class="cr-ipam-find-form" role="search" @submit.prevent="onQuickFind">
        <label :for="findIpId" class="cr-sr-only">Find an IP address, MAC, VM, host, switch, port group, VLAN, tag or user</label>
        <Icon name="search" :size="16" />
        <input
          :id="findIpId"
          v-model="quickFindQuery"
          type="search"
          class="cr-input"
          placeholder="Find IP, MAC, VM, port group, VLAN, tag or user…"
          data-testid="ipam-find-input"
        />
        <button type="submit" class="cr-btn cr-btn-sm" data-testid="ipam-find-btn">Find</button>
      </form>
      <dl class="cr-ipam-kpis" data-testid="ipam-kpi-row">
        <div>
          <dt>Subnets</dt>
          <dd><span class="cr-num" data-testid="ipam-kpi-subnets">{{ summary?.total_subnets ?? 0 }}</span> · {{ summary?.supernet_count ?? 0 }} supernets</dd>
        </div>
        <div>
          <dt>User ranges</dt>
          <dd><span class="cr-num" data-testid="ipam-kpi-user-ranges">{{ summary?.user_range_count ?? 0 }}</span></dd>
        </div>
        <div>
          <dt>Tracked IPs</dt>
          <dd>
            <span class="cr-num" data-testid="ipam-kpi-tracked">{{ summary?.tracked_ips ?? 0 }}</span>
            · {{ summary?.used_ips ?? 0 }} used · {{ summary?.reserved_ips ?? 0 }} reserved · {{ summary?.transient_ips ?? 0 }} transient
          </dd>
        </div>
        <div :class="{ 'is-alert': openConflictCount > 0 }">
          <dt>Open conflicts</dt>
          <dd><span class="cr-num" data-testid="ipam-kpi-conflicts">{{ openConflictCount }}</span></dd>
        </div>
        <div>
          <dt>Last scan</dt>
          <dd>{{ summary?.last_scan ? formatUtcTimestamp(summary.last_scan.completed_at) : 'Not scanned yet' }}</dd>
        </div>
      </dl>
    </div>

    <ErrorBanner v-if="error" :error="error" retryable @retry="loadAll" />

    <LoadingState v-if="loading && !summary" label="Loading IPAM workspace…" />

    <!-- SUB-TAB 1: Subnets & User-Tagged Ranges -->
    <template v-else-if="activeSubTab === 'subnets'">
      <section
        class="cr-panel"
        aria-labelledby="cr-ipam-subnets-heading"
        data-testid="ipam-subnets-section"
      >
        <header class="cr-panel-head">
          <h2 id="cr-ipam-subnets-heading" class="cr-panel-title">Subnets · {{ platformId ? platformNames[platformId] ?? platformId : 'all platforms' }}</h2>
          <form class="cr-ipam-filter" @submit.prevent="loadAll">
            <label :for="subSearchId" class="cr-sr-only">Search subnets, users or CIDR</label>
            <input
              :id="subSearchId"
              v-model="subnetSearch"
              type="search"
              class="cr-input"
              placeholder="Filter CIDR, name, user, VLAN"
              data-testid="ipam-subnet-search"
            />
            <label :for="subTagId" class="cr-sr-only">Tag filter</label>
            <input
              :id="subTagId"
              v-model="subnetTagFilter"
              type="text"
              class="cr-input"
              placeholder="Tag, e.g. team:ops"
              data-testid="ipam-subnet-tag-filter"
            />
            <label class="cr-checkbox-row">
              <input
                v-model="userRangesOnly"
                type="checkbox"
                data-testid="ipam-user-ranges-only"
                @change="loadAll"
              />
              <span>User ranges only</span>
            </label>
            <button type="submit" class="cr-btn cr-btn-sm">Apply</button>
          </form>
        </header>

        <EmptyState
          v-if="subnets.length === 0"
          title="No subnets match"
          description="Create a subnet or assign a tagged range to a user so they can provision topology components."
          icon="subnet"
        />

        <div v-else class="cr-table-scroll" tabindex="0" role="region" aria-label="Subnets table">
          <table class="cr-table cr-ipam-table" data-testid="ipam-subnets-table">
            <caption>IPAM subnets, supernets and user-assigned provisioning ranges</caption>
            <thead>
              <tr>
                <th scope="col">Subnet</th>
                <th scope="col">Name</th>
                <th scope="col">VLAN</th>
                <th scope="col">Platform</th>
                <th scope="col">Plane</th>
                <th scope="col">Utilisation</th>
                <th scope="col">Status</th>
                <th scope="col" class="cr-col-actions"><span class="cr-sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="sub in subnets"
                :key="sub.id"
                :class="{ 'is-selected': sub.id === selectedSubnetId }"
                :data-testid="`ipam-subnet-row-${sub.cidr}`"
              >
                <td>
                  <button
                    type="button"
                    class="cr-ipam-cidr"
                    :aria-pressed="sub.id === selectedSubnetId"
                    :aria-label="`Show address map for ${sub.cidr}`"
                    @click="selectSubnet(sub.id)"
                  >{{ sub.cidr }}</button>
                </td>
                <td>
                  <span class="cr-ipam-name">{{ sub.name }}</span>
                  <span v-if="sub.assigned_user" class="cr-ipam-user">
                    <StatusBadge
                      status="active"
                      tone="neutral"
                      :label="sub.assigned_user"
                      icon="user"
                      :data-testid="`subnet-user-${sub.cidr}`"
                    />
                  </span>
                  <StatusBadge v-if="sub.is_supernet" status="info" tone="info" label="Supernet" />
                </td>
                <td class="cr-num">{{ sub.vlan_id ?? '—' }}</td>
                <td>{{ (sub.platform_id && platformNames[sub.platform_id]) || sub.site || '—' }}</td>
                <td>{{ planeLabel(sub.plane) }}</td>
                <td>
                  <div class="cr-ipam-util-cell">
                  <div
                    class="cr-ipam-util"
                    :class="{ 'is-sim': isSimulatedSubnet(sub) }"
                    role="img"
                    :aria-label="utilLabel(sub)"
                  >
                    <span class="is-used" :style="{ width: segPct(sub, 'used') }" />
                    <span class="is-reserved" :style="{ width: segPct(sub, 'reserved') }" />
                    <span class="is-transient" :style="{ width: segPct(sub, 'transient') }" />
                    <span class="is-conflict" :style="{ width: segPct(sub, 'conflict') }" />
                  </div>
                  <span class="cr-num cr-ipam-util-text">
                    {{ sub.utilization.used + sub.utilization.reserved + sub.utilization.transient }} / {{ sub.utilization.usable_total }} · {{ Math.round(sub.utilization.utilization_percent) }} %
                  </span>
                  </div>
                </td>
                <td>
                  <StatusBadge :status="subnetStatus(sub).status" :tone="subnetStatus(sub).tone" :label="subnetStatus(sub).label" />
                </td>
                <td class="cr-col-actions">
                  <OverflowMenu
                    :label="`Actions for ${sub.cidr}`"
                    :actions="subnetActions(sub)"
                    @select="(id) => onSubnetAction(sub, id)"
                  />
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <div class="cr-ipam-lower">
        <IpamAddressMap
          :subnet="selectedSubnet"
          :addresses="mapAddresses"
          :loading="mapLoading"
          :simulated="selectedSubnet ? isSimulatedSubnet(selectedSubnet) : false"
        />

        <section class="cr-panel" aria-labelledby="cr-ipam-holds-heading" data-testid="ipam-conflicts-holds">
          <header class="cr-panel-head">
            <h2 id="cr-ipam-holds-heading" class="cr-panel-title">Conflicts and holds</h2>
          </header>
          <div class="cr-panel-body">
            <p v-if="openConflicts.length === 0" class="cr-ipam-muted">No open address conflicts.</p>
            <article
              v-for="conf in openConflicts.slice(0, 2)"
              :key="conf.id"
              class="cr-ipam-conflict"
              :data-testid="`ipam-conflict-summary-${conf.id}`"
            >
              <p class="cr-ipam-conflict-head">
                <Icon name="x-circle" :size="16" />
                <span class="cr-mono">{{ conf.ip }}</span>
                <span class="cr-ipam-conflict-time">detected {{ formatClock(conf.detected_at) }}</span>
              </p>
              <p class="cr-ipam-conflict-body">
                Claimed by
                <template v-for="(c, i) in conf.claimants" :key="`${c.asset_id}-${i}`">
                  <strong>{{ c.asset_name }}</strong><template v-if="c.platform_id"> on {{ platformNames[c.platform_id] ?? c.platform_id }}</template><template v-if="i < conf.claimants.length - 1"> and by </template>
                </template>.
                <span v-if="conf.detail"> {{ conf.detail }}</span>
              </p>
              <div v-if="canManage" class="cr-cluster">
                <button type="button" class="cr-btn cr-btn-sm" @click="openResolveConflictModal(conf)">
                  <Icon name="wrench" :size="14" />
                  Resolve…
                </button>
              </div>
            </article>
            <h3 class="cr-ipam-subhead">Holds</h3>
            <p v-if="holds.length === 0" class="cr-ipam-muted">No reserved or transient addresses in this subnet.</p>
            <ul v-else class="cr-ipam-holds">
              <li v-for="h in holds" :key="h.key">
                <span class="cr-mono">{{ h.what }}</span>
                <span class="cr-ipam-hold-who">{{ h.who }}</span>
                <StatusBadge :status="h.status" :label="h.label" />
              </li>
            </ul>
          </div>
        </section>
      </div>
    </template>

    <!-- SUB-TAB 2: IP Address Tracker -->
    <section
      v-else-if="activeSubTab === 'tracker'"
      class="cr-card"
      aria-label="IP Address Tracker"
      data-testid="ipam-tracker-section"
    >
      <div class="cr-filter-row">
        <div class="cr-filter-field">
          <label :for="addrStatusId" class="cr-field-label">Status</label>
          <select
            :id="addrStatusId"
            v-model="addressStatusFilter"
            class="cr-select"
            data-testid="ipam-addr-status-filter"
            @change="loadAll"
          >
            <option value="">All statuses</option>
            <option value="used">Used</option>
            <option value="reserved">Reserved</option>
            <option value="transient">Transient</option>
            <option value="conflict">Conflict</option>
            <option value="available">Available</option>
          </select>
        </div>
        <div class="cr-filter-field">
          <label :for="addrSubnetId" class="cr-field-label">Subnet</label>
          <select
            :id="addrSubnetId"
            v-model="addressSubnetFilter"
            class="cr-select"
            data-testid="ipam-addr-subnet-filter"
            @change="loadAll"
          >
            <option value="">All subnets</option>
            <option v-for="sub in subnets" :key="sub.id" :value="sub.id">
              {{ sub.cidr }} — {{ sub.name }}
            </option>
          </select>
        </div>
        <button
          v-if="addressSubnetFilter || addressStatusFilter || quickFindQuery"
          type="button"
          class="cr-btn cr-btn-sm cr-btn-ghost"
          @click="
            addressSubnetFilter = '';
            addressStatusFilter = '';
            quickFindQuery = '';
            loadAll()
          "
        >
          Clear filters
        </button>
      </div>

      <EmptyState
        v-if="addresses.length === 0"
        title="No tracked IP addresses"
        description="Run a virtualization network scan or launch a topology instance to populate tracked IP addresses."
        icon="search"
      />

      <div v-else class="cr-table-scroll" tabindex="0" role="region" aria-label="Tracked IP addresses table">
        <table class="cr-table" data-testid="ipam-addresses-table">
          <caption>Tracked IP addresses across VMs, ESXi hosts, switches, port groups, and reservations</caption>
          <thead>
            <tr>
              <th scope="col">IP Address</th>
              <th scope="col">Status</th>
              <th scope="col">Asset / Hostname / MAC</th>
              <th scope="col">Switch / Port Group / VLAN</th>
              <th scope="col">Assigned User</th>
              <th scope="col">Tags</th>
              <th v-if="canManage" scope="col">Actions</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="addr in addresses"
              :key="addr.id"
              :data-testid="`ipam-addr-row-${addr.ip}`"
            >
              <td>
                <code style="font-weight: 700">{{ addr.ip }}</code>
                <div v-if="addr.reservation_id" style="font-size: 11px; color: var(--cr-ink-muted)">
                  {{ addr.reservation_id }}
                </div>
              </td>
              <td>
                <StatusBadge
                  :status="addr.status"
                  :tone="
                    addr.status === 'conflict'
                      ? 'danger'
                      : addr.status === 'used'
                        ? 'success'
                        : addr.status === 'reserved'
                          ? 'info'
                          : addr.status === 'transient'
                            ? 'warning'
                            : 'neutral'
                  "
                />
              </td>
              <td>
                <div><strong>{{ addr.asset_name || addr.hostname || '—' }}</strong></div>
                <div style="font-size: 11.5px; color: var(--cr-ink-muted)">
                  <span v-if="addr.asset_kind">{{ addr.asset_kind }}</span>
                  <code v-if="addr.mac_address" style="margin-left: 6px">{{ addr.mac_address }}</code>
                </div>
              </td>
              <td>
                <div style="font-size: 12px">
                  <code>{{ addr.switch_name || '—' }}</code>
                  <span v-if="addr.portgroup_name"> / {{ addr.portgroup_name }}</span>
                </div>
                <div v-if="addr.vlan_id !== null" style="font-size: 11px; color: var(--cr-ink-muted)">
                  VLAN {{ addr.vlan_id }}
                </div>
              </td>
              <td>
                <code v-if="addr.assigned_user">{{ addr.assigned_user }}</code>
                <span v-else style="color: var(--cr-ink-muted)">—</span>
              </td>
              <td>
                <div style="display: flex; flex-wrap: wrap; gap: 4px">
                  <span v-for="tg in addr.tags" :key="tg" class="cr-tag-chip">{{ tg }}</span>
                  <span v-if="addr.tags.length === 0" style="color: var(--cr-ink-muted)">—</span>
                </div>
              </td>
              <td v-if="canManage">
                <button
                  type="button"
                  class="cr-btn cr-btn-sm"
                  :data-testid="`ipam-edit-addr-${addr.ip}`"
                  @click="openEditAddressModal(addr)"
                >
                  Tag / Edit
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- SUB-TAB 3: Subnetting & IP Planner -->
    <section
      v-else-if="activeSubTab === 'planner'"
      class="cr-card"
      aria-label="IP Subnetting and Planning Calculator"
      data-testid="ipam-planner-section"
    >
      <h2 class="cr-section-title">IP Subnetting &amp; Address Space Planner</h2>
      <p class="cr-field-desc" style="margin-bottom: 12px">
        Calculate network boundaries, plan CIDR splits, check live overlaps against existing IPAM subnets, and create tagged user IP ranges directly from free blocks.
      </p>

      <form class="cr-filter-row" @submit.prevent="onRunCalculator">
        <div class="cr-filter-field">
          <label :for="calcCidrId" class="cr-field-label">Base CIDR</label>
          <input
            :id="calcCidrId"
            v-model="calcCidr"
            type="text"
            class="cr-input"
            placeholder="e.g. 10.10.0.0/20"
            data-testid="ipam-calc-cidr-input"
          />
        </div>
        <div class="cr-filter-field" style="max-width: 180px">
          <label :for="calcSplitId" class="cr-field-label">Split to prefix (optional)</label>
          <input
            :id="calcSplitId"
            v-model="calcSplitPrefix"
            type="number"
            min="1"
            max="128"
            class="cr-input"
            placeholder="e.g. 24"
            data-testid="ipam-calc-split-input"
          />
        </div>
        <button type="submit" class="cr-btn cr-btn-primary cr-btn-sm" data-testid="ipam-calc-run-btn">
          Calculate &amp; Plan
        </button>
      </form>

      <div v-if="calcError" class="cr-banner cr-banner-danger" style="margin-top: 10px">
        {{ calcError }}
      </div>

      <template v-if="calcResult">
        <dl class="cr-calc-grid" data-testid="ipam-calc-summary">
          <div><dt>Canonical CIDR</dt><dd><code>{{ calcResult.calculation.cidr }}</code></dd></div>
          <div><dt>Network</dt><dd><code>{{ calcResult.calculation.network_address }}</code></dd></div>
          <div><dt>Broadcast</dt><dd><code>{{ calcResult.calculation.broadcast_address }}</code></dd></div>
          <div><dt>Netmask</dt><dd><code>{{ calcResult.calculation.netmask }}</code></dd></div>
          <div><dt>Usable Hosts</dt><dd><strong>{{ calcResult.calculation.usable_hosts.toLocaleString() }}</strong></dd></div>
          <div>
            <dt>Usable Range</dt>
            <dd><code>{{ calcResult.calculation.first_usable }} – {{ calcResult.calculation.last_usable }}</code></dd>
          </div>
        </dl>

        <div v-if="calcResult.planned_blocks.length > 0" style="margin-top: 14px">
          <h3 class="cr-subsection-title">
            Planned /{{ calcSplitPrefix }} Blocks ({{ calcResult.planned_blocks.length }})
          </h3>
          <div class="cr-table-scroll" tabindex="0" role="region" aria-label="Planned split blocks">
            <table class="cr-table" data-testid="ipam-planner-blocks-table">
              <caption>Planned subnet blocks with live overlap verification</caption>
              <thead>
                <tr>
                  <th scope="col">CIDR Block</th>
                  <th scope="col">Usable Range</th>
                  <th scope="col">Usable Hosts</th>
                  <th scope="col">Availability</th>
                  <th v-if="canManage" scope="col">Action</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="blk in calcResult.planned_blocks" :key="blk.cidr">
                  <td><code>{{ blk.cidr }}</code></td>
                  <td><code>{{ blk.first_usable }} – {{ blk.last_usable }}</code></td>
                  <td style="font-family: var(--cr-mono)">{{ blk.usable_hosts }}</td>
                  <td>
                    <StatusBadge
                      :status="blk.available ? 'active' : 'failed'"
                      :tone="blk.available ? 'success' : 'warning'"
                      :label="blk.available ? 'Free' : `Overlaps (${blk.overlapping_subnet_ids.length})`"
                    />
                  </td>
                  <td v-if="canManage">
                    <button
                      type="button"
                      class="cr-btn cr-btn-sm"
                      :disabled="!blk.available"
                      @click="openCreateSubnetModal(blk.cidr)"
                    >
                      Assign / Create
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </template>
    </section>

    <!-- SUB-TAB 4: IP Conflicts -->
    <section
      v-else-if="activeSubTab === 'conflicts'"
      class="cr-card"
      aria-label="IP Address Conflicts"
      data-testid="ipam-conflicts-section"
    >
      <div style="display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 12px; flex-wrap: wrap">
        <div>
          <h2 class="cr-section-title" style="margin-bottom: 2px">IP Address Conflict Resolution</h2>
          <p class="cr-field-desc">
            Automatically detects duplicate IPs across VMs/hosts, unmanaged VMs intruding on user-assigned ranges, and overlapping subnets.
          </p>
        </div>
        <select
          v-model="conflictStatusFilter"
          class="cr-select"
          style="width: auto"
          aria-label="Filter conflicts by status"
          data-testid="ipam-conflict-status-filter"
          @change="loadAll"
        >
          <option value="open">Open conflicts</option>
          <option value="resolved">Resolved</option>
          <option value="ignored">Ignored</option>
          <option value="">All conflicts</option>
        </select>
      </div>

      <EmptyState
        v-if="conflicts.length === 0"
        title="No IP conflicts detected"
        description="All discovered virtualization assets and user-assigned IP ranges are conflict-free."
        icon="check"
      />

      <div v-else class="cr-conflicts-list">
        <article
          v-for="conf in conflicts"
          :key="conf.id"
          class="cr-conflict-card"
          :data-testid="`ipam-conflict-card-${conf.id}`"
        >
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap">
            <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
              <code style="font-weight: 700; font-size: 13.5px">{{ conf.ip }}</code>
              <StatusBadge
                :status="conf.severity"
                :tone="conf.severity === 'critical' ? 'danger' : 'warning'"
                :label="conf.kind.replace(/_/g, ' ')"
              />
              <StatusBadge :status="conf.status" />
            </div>
            <button
              v-if="canManage && conf.status === 'open'"
              type="button"
              class="cr-btn cr-btn-primary cr-btn-sm"
              :data-testid="`ipam-resolve-conflict-${conf.id}`"
              @click="openResolveConflictModal(conf)"
            >
              Resolve Conflict
            </button>
          </div>
          <p style="margin: 6px 0; font-size: 13px; color: var(--cr-ink)">{{ conf.detail }}</p>
          <div v-if="conf.claimants.length > 0" class="cr-claimants-list">
            <span v-for="(cl, idx) in conf.claimants" :key="`${cl.asset_id}-${idx}`" class="cr-tag-chip">
              {{ cl.asset_kind }}: {{ cl.asset_name }}
              <template v-if="cl.mac_address"> ({{ cl.mac_address }})</template>
            </span>
          </div>
          <div v-if="conf.resolution_note" style="margin-top: 6px; font-size: 12px; color: var(--cr-ink-secondary)">
            Resolution ({{ conf.resolution_action }} by {{ conf.resolved_by }}): {{ conf.resolution_note }}
          </div>
        </article>
      </div>
    </section>

    <!-- Create / Edit Subnet & User IP Range Modal -->
    <ModalDialog
      :open="subnetModalOpen"
      :title="editingSubnet ? `Edit IPAM Subnet ${editingSubnet.cidr}` : 'Create IPAM Subnet / User IP Range'"
      wide
      test-id="ipam-subnet-modal"
      @close="subnetModalOpen = false"
    >
      <form id="cr-ipam-subnet-form" class="cr-modal-grid" @submit.prevent="onSubmitSubnet">
        <div class="cr-field">
          <label class="cr-field-label">Name *</label>
          <input v-model="formName" required class="cr-input" data-testid="ipam-form-name" />
        </div>
        <div class="cr-field">
          <label class="cr-field-label">CIDR *</label>
          <input
            v-model="formCidr"
            required
            :disabled="Boolean(editingSubnet)"
            class="cr-input"
            placeholder="e.g. 10.10.64.0/22"
            data-testid="ipam-form-cidr"
          />
        </div>
        <div class="cr-field">
          <label class="cr-field-label">Assigned User (for provisioning)</label>
          <input
            v-model="formAssignedUser"
            class="cr-input"
            placeholder="User ID (usr_...) or login (e.g. operator)"
            data-testid="ipam-form-user"
          />
        </div>
        <div class="cr-field">
          <label class="cr-field-label">Tenant</label>
          <input v-model="formTenant" class="cr-input" placeholder="e.g. acme" data-testid="ipam-form-tenant" />
        </div>
        <div class="cr-field">
          <label class="cr-field-label">Plane</label>
          <select v-model="formPlane" class="cr-select" data-testid="ipam-form-plane">
            <option value="">Any plane</option>
            <option value="lab_data">lab_data</option>
            <option value="management">management</option>
            <option value="evidence">evidence</option>
            <option value="access">access</option>
            <option value="control">control</option>
          </select>
        </div>
        <div class="cr-field">
          <label class="cr-field-label">Site</label>
          <input v-model="formSite" class="cr-input" placeholder="e.g. mock-1" data-testid="ipam-form-site" />
        </div>
        <div class="cr-field">
          <label class="cr-field-label">VLAN ID</label>
          <input v-model="formVlan" type="number" min="0" max="4094" class="cr-input" data-testid="ipam-form-vlan" />
        </div>
        <div class="cr-field">
          <label class="cr-field-label">Port Group / Switch</label>
          <input v-model="formPortgroup" class="cr-input" placeholder="Port group name" data-testid="ipam-form-portgroup" />
        </div>
        <div class="cr-field" style="grid-column: 1 / -1">
          <label class="cr-field-label">Tags (comma-separated, e.g. team:red, env:lab, vlan:120)</label>
          <input v-model="formTags" class="cr-input" data-testid="ipam-form-tags" />
        </div>
        <div class="cr-field" style="grid-column: 1 / -1">
          <label class="cr-field-label">Description</label>
          <input v-model="formDescription" class="cr-input" data-testid="ipam-form-desc" />
        </div>
        <label v-if="!editingSubnet" class="cr-check-label" style="grid-column: 1 / -1">
          <input v-model="formIsSupernet" type="checkbox" data-testid="ipam-form-supernet" />
          <span>Mark as Supernet container (cannot be assigned directly to one user)</span>
        </label>
      </form>
      <template #footer>
        <button type="button" class="cr-btn" @click="subnetModalOpen = false">Cancel</button>
        <button
          type="submit"
          form="cr-ipam-subnet-form"
          class="cr-btn cr-btn-primary"
          :disabled="busy"
          data-testid="ipam-form-submit"
        >
          {{ editingSubnet ? 'Save Changes' : 'Create Subnet' }}
        </button>
      </template>
    </ModalDialog>

    <!-- Split Subnet Modal -->
    <ModalDialog
      :open="splitModalOpen"
      :title="`Split Subnet ${splitTargetSubnet?.cidr ?? ''}`"
      test-id="ipam-split-modal"
      @close="splitModalOpen = false"
    >
      <form id="cr-ipam-split-form" style="display: flex; flex-direction: column; gap: 10px" @submit.prevent="onSubmitSplit">
        <div class="cr-field">
          <label class="cr-field-label">Child Prefix Length *</label>
          <input v-model="splitPrefixInput" type="number" min="1" max="128" required class="cr-input" />
        </div>
        <div class="cr-field">
          <label class="cr-field-label">Child Name Prefix</label>
          <input v-model="splitNamePrefix" class="cr-input" />
        </div>
        <div class="cr-field">
          <label class="cr-field-label">Additional Tags (comma-separated)</label>
          <input v-model="splitTagsInput" class="cr-input" />
        </div>
      </form>
      <template #footer>
        <button type="button" class="cr-btn" @click="splitModalOpen = false">Cancel</button>
        <button type="submit" form="cr-ipam-split-form" class="cr-btn cr-btn-primary" :disabled="busy">
          Split Subnet
        </button>
      </template>
    </ModalDialog>

    <!-- Auto-Assign User Ranges Modal -->
    <ModalDialog
      :open="autoAssignOpen"
      title="Auto-Assign Tagged User IP Ranges"
      test-id="ipam-auto-assign-modal"
      @close="autoAssignOpen = false"
    >
      <form id="cr-ipam-auto-form" style="display: flex; flex-direction: column; gap: 10px" @submit.prevent="onSubmitAutoAssign">
        <p class="cr-field-desc">
          Automatically carves non-overlapping tagged IP ranges from every plane pool of the inventory site and assigns them to the user for provisioning.
        </p>
        <div class="cr-field">
          <label class="cr-field-label">User ID or Login *</label>
          <input v-model="autoUser" required class="cr-input" placeholder="e.g. usr_... or trainee1" data-testid="ipam-auto-user" />
        </div>
        <div class="cr-field">
          <label class="cr-field-label">Tenant *</label>
          <input v-model="autoTenant" required class="cr-input" placeholder="e.g. acme" data-testid="ipam-auto-tenant" />
        </div>
        <div class="cr-field">
          <label class="cr-field-label">Site (blank for all sites)</label>
          <input v-model="autoSite" class="cr-input" placeholder="e.g. mock-1" data-testid="ipam-auto-site" />
        </div>
        <div class="cr-field">
          <label class="cr-field-label">Custom Tags (comma-separated)</label>
          <input v-model="autoTags" class="cr-input" placeholder="e.g. team:blue, cohort:2026" data-testid="ipam-auto-tags" />
        </div>
      </form>
      <template #footer>
        <button type="button" class="cr-btn" @click="autoAssignOpen = false">Cancel</button>
        <button
          type="submit"
          form="cr-ipam-auto-form"
          class="cr-btn cr-btn-primary"
          :disabled="busy"
          data-testid="ipam-auto-submit"
        >
          Auto-Assign Ranges
        </button>
      </template>
    </ModalDialog>

    <!-- Edit IP Address Modal -->
    <ModalDialog
      :open="addrModalOpen"
      :title="`Edit IP Address ${editingAddress?.ip ?? ''}`"
      test-id="ipam-addr-modal"
      @close="addrModalOpen = false"
    >
      <form id="cr-ipam-addr-form" style="display: flex; flex-direction: column; gap: 10px" @submit.prevent="onSubmitAddress">
        <div class="cr-field">
          <label class="cr-field-label">Status</label>
          <select v-model="addrFormStatus" class="cr-select" data-testid="ipam-addr-status-input">
            <option value="used">Used</option>
            <option value="reserved">Reserved</option>
            <option value="available">Available</option>
            <option value="transient">Transient</option>
            <option value="conflict">Conflict</option>
          </select>
        </div>
        <div class="cr-field">
          <label class="cr-field-label">Hostname</label>
          <input v-model="addrFormHostname" class="cr-input" />
        </div>
        <div class="cr-field">
          <label class="cr-field-label">Assigned User</label>
          <input v-model="addrFormUser" class="cr-input" />
        </div>
        <div class="cr-field">
          <label class="cr-field-label">Tags (comma-separated)</label>
          <input v-model="addrFormTags" class="cr-input" data-testid="ipam-addr-tags-input" />
        </div>
        <div class="cr-field">
          <label class="cr-field-label">Description</label>
          <input v-model="addrFormDesc" class="cr-input" />
        </div>
      </form>
      <template #footer>
        <button type="button" class="cr-btn" @click="addrModalOpen = false">Cancel</button>
        <button
          type="submit"
          form="cr-ipam-addr-form"
          class="cr-btn cr-btn-primary"
          :disabled="busy"
          data-testid="ipam-addr-submit"
        >
          Save IP
        </button>
      </template>
    </ModalDialog>

    <!-- Resolve Conflict Modal -->
    <ModalDialog
      :open="resolveModalOpen"
      :title="`Resolve Conflict on ${resolvingConflict?.ip ?? ''}`"
      test-id="ipam-resolve-modal"
      @close="resolveModalOpen = false"
    >
      <form id="cr-ipam-resolve-form" style="display: flex; flex-direction: column; gap: 10px" @submit.prevent="onSubmitResolveConflict">
        <div class="cr-field">
          <label class="cr-field-label">Resolution Action</label>
          <select v-model="resolveAction" class="cr-select" data-testid="ipam-resolve-action">
            <option value="keep_primary">Keep primary asset</option>
            <option value="release_stale">Release stale IP record</option>
            <option value="acknowledge">Acknowledge and mark resolved</option>
            <option value="ignore">Ignore conflict</option>
          </select>
        </div>
        <div class="cr-field">
          <label class="cr-field-label">Resolution Note</label>
          <input v-model="resolveNote" class="cr-input" placeholder="Document how conflict was resolved…" data-testid="ipam-resolve-note" />
        </div>
      </form>
      <template #footer>
        <button type="button" class="cr-btn" @click="resolveModalOpen = false">Cancel</button>
        <button
          type="submit"
          form="cr-ipam-resolve-form"
          class="cr-btn cr-btn-primary"
          :disabled="busy"
          data-testid="ipam-resolve-submit"
        >
          Confirm Resolution
        </button>
      </template>
    </ModalDialog>
  </div>
</template>

<style scoped>
.cr-filter-row {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
  margin-bottom: 12px;
}
.cr-filter-field {
  flex: 1 1 180px;
  min-width: 150px;
}
.cr-check-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--cr-ink);
  padding-bottom: 6px;
  cursor: pointer;
}
.cr-section-title {
  font-size: 15px;
  font-weight: 700;
  margin: 0 0 8px;
  color: var(--cr-ink);
}
.cr-subsection-title {
  font-size: 13.5px;
  font-weight: 700;
  margin: 0 0 8px;
  color: var(--cr-ink);
}
.cr-tag-chip {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--cr-neutral-bg);
  color: var(--cr-neutral-ink);
  border: 1px solid var(--cr-neutral-border);
  font-family: var(--cr-mono);
}
.cr-link-btn {
  background: none;
  border: none;
  padding: 0;
  color: var(--cr-ink);
  text-decoration: underline;
  cursor: pointer;
  font-weight: 700;
}
.cr-link-btn:focus-visible {
  outline: 2px solid var(--cr-focus-ring);
  outline-offset: 2px;
}
.cr-calc-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(175px, 1fr));
  gap: 10px;
  padding: 12px;
  border-radius: 8px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  margin: 0;
}
.cr-calc-grid dt {
  font-size: 11px;
  text-transform: uppercase;
  color: var(--cr-ink-muted);
  margin-bottom: 2px;
}
.cr-calc-grid dd {
  margin: 0;
  font-size: 13px;
  color: var(--cr-ink);
}
.cr-conflicts-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.cr-conflict-card {
  padding: 12px 14px;
  border-radius: 10px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  border-left: 3px solid var(--cr-danger-ink);
}
.cr-claimants-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.cr-modal-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px 14px;
}
</style>
<style src="../ipam.css"></style>
