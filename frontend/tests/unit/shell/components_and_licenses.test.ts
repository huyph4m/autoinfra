import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { describe, expect, it, vi } from 'vitest'
import {
  collectRuntimePackagesFromManifest,
  readLicenseInventory,
  verifyBundledLicenses,
} from '../../../scripts/licensePlugin.ts'
import {
  ApiError,
  ConfirmDialog,
  DataTable,
  ErrorBanner,
  type EventSourceLike,
  StatusBadge,
  applyClientTableOps,
  ariaSortFor,
  clearToasts,
  formatBadgeLabel,
  formatStatusSentence,
  nextSortToken,
  pushToast,
  requestConfirmation,
  resolveBadgeTone,
  resolveStatusMeta,
  settleConfirmation,
  useLiveStream,
  useToasts,
} from '../../../src/shell'

const FRONTEND_ROOT = fileURLToPath(new URL('../../..', import.meta.url))
const LICENSES_PATH = path.join(FRONTEND_ROOT, 'LICENSES.json')

describe('ErrorBanner, ConfirmDialog, StatusBadge, DataTable, and Toasts (Criterion 7)', () => {
  it('renders stable machine-readable error code and message in ErrorBanner without leaking secret material', async () => {
    const apiErr = new ApiError(409, 'scenario_in_use', 'Cannot delete scenario while 2 instances are active.', {}, 5)
    const html = await renderToString(createSSRApp(ErrorBanner, { error: apiErr, retryable: true }))
    expect(html).toContain('scenario_in_use')
    expect(html).toContain('Cannot delete scenario while 2 instances are active.')
    expect(html).toContain('Retry recommended after 5s.')

    // Secret marker screening in ErrorBanner and Toasts
    const secretLeak = new ApiError(500, 'engine_failed', 'failed with -----BEGIN PRIVATE KEY----- SECRET999')
    const redactedHtml = await renderToString(createSSRApp(ErrorBanner, { error: secretLeak }))
    expect(redactedHtml).toContain('engine_failed')
    expect(redactedHtml).not.toContain('SECRET999')

    clearToasts()
    pushToast('leaked -----BEGIN RSA PRIVATE KEY----- SECRET999', { tone: 'error', code: 'bad' })
    const { toasts } = useToasts()
    expect(toasts.value[0].message).not.toContain('SECRET999')
    clearToasts()
  })

  it('gates destructive operations through requestConfirmation and ConfirmDialog', async () => {
    const pending = requestConfirmation({
      title: 'Tear down instance?',
      message: 'All VMs and port groups recorded in receipts will be destroyed.',
      confirmLabel: 'Tear down',
      requireReason: true,
    })
    settleConfirmation(false)
    expect(await pending).toEqual({ confirmed: false, reason: '' })

    const second = requestConfirmation({
      title: 'Emergency stop run?',
      message: 'Halts all active stimulus adapters immediately.',
      requireReason: true,
    })
    settleConfirmation(true, '  target health threshold breached  ')
    expect(await second).toEqual({
      confirmed: true,
      reason: 'target health threshold breached',
    })

    const dialogHtml = await renderToString(
      createSSRApp(ConfirmDialog, {
        open: true,
        title: 'Delete scenario',
        message: 'Permanent deletion cannot be undone.',
        requireText: 'prod-ngfw',
        requireReason: true,
      }),
    )
    expect(dialogHtml).toContain('data-testid="confirm-dialog"')
    expect(dialogHtml).toContain('data-testid="confirm-reason-input"')
    expect(dialogHtml).toContain('data-testid="confirm-text-input"')
  })

  it('maps domain statuses and safety classes to distinct accessible tones in StatusBadge', async () => {
    expect(resolveBadgeTone('active')).toBe('success')
    // UX-AUDIT §9.9 safety-class mapping (Direction C)
    expect(resolveBadgeTone('standard_training')).toBe('neutral')
    expect(resolveBadgeTone('controlled_validation')).toBe('info')
    expect(resolveBadgeTone('degraded')).toBe('warning')
    expect(resolveBadgeTone('live_fire_poc')).toBe('warning')
    expect(resolveBadgeTone('prohibited')).toBe('danger')
    expect(resolveStatusMeta('prohibited').emphasis).toBe('solid')
    expect(resolveStatusMeta('stopped')).toMatchObject({ tone: 'danger', emphasis: 'solid' })
    expect(resolveStatusMeta('suspended').tone).toBe('neutral')
    expect(resolveStatusMeta('valid').tone).toBe('success')
    expect(resolveStatusMeta('partial').tone).toBe('warning')
    expect(resolveStatusMeta('simulated').tone).toBe('sim')
    expect(resolveStatusMeta('never-seen-status').tone).toBe('neutral')
    expect(formatStatusSentence('waiting_for_approval')).toBe('Waiting for approval')
    expect(resolveBadgeTone('invalid')).toBe('danger')
    expect(resolveBadgeTone('provisioning')).toBe('info')
    expect(resolveBadgeTone('archived')).toBe('neutral')
    expect(formatBadgeLabel('live_fire_poc')).toBe('Live Fire POC')

    const html = await renderToString(createSSRApp(StatusBadge, { status: 'live_fire_poc' }))
    expect(html).toContain('Live Fire POC')
    expect(html).toContain('cr-tone-warning')
    // Every pill carries a glyph, never colour alone.
    expect(html).toContain('<svg')
  })

  it('implements T45 search, sort, and limit/offset pagination conventions in DataTable', async () => {
    expect(nextSortToken('', 'created_at')).toBe('created_at')
    expect(nextSortToken('created_at', 'created_at')).toBe('-created_at')
    expect(nextSortToken('-created_at', 'created_at')).toBe('created_at')
    expect(ariaSortFor('-created_at', 'created_at', true)).toBe('descending')
    expect(ariaSortFor('created_at', 'created_at', true)).toBe('ascending')
    expect(ariaSortFor('name', 'created_at', true)).toBe('none')

    const columns = [
      { key: 'name', label: 'Scenario', sortable: true },
      { key: 'status', label: 'Status', sortable: true },
    ]
    const rows = [
      { id: 'scn_1', name: 'WAF Demo', status: 'approved' },
      { id: 'scn_2', name: 'AD Lateral Movement', status: 'draft' },
      { id: 'scn_3', name: 'Zero Trust Proxy', status: 'approved' },
    ]

    const result = applyClientTableOps(rows, columns, {
      q: 'approved',
      sort: '-name',
      limit: 1,
      offset: 0,
    })
    expect(result.total).toBe(2)
    expect(result.items).toEqual([{ id: 'scn_3', name: 'Zero Trust Proxy', status: 'approved' }])

    const tableHtml = await renderToString(
      createSSRApp(DataTable, {
        columns,
        items: rows.slice(0, 2),
        total: 42,
        limit: 10,
        offset: 10,
        sort: '-name',
      }),
    )
    expect(tableHtml).toContain('Showing 11–12 of 42')
    expect(tableHtml).toContain('aria-sort="descending"')
  })
})

describe('useLiveStream SSE helper', () => {
  it('connects with credentials, parses JSON frames, tracks lastEventId (`after`), and reconnects', () => {
    vi.useFakeTimers()
    try {
      const openedUrls: string[] = []
      let currentMock: (EventSourceLike & { emit: (id: string, data: unknown) => void; fail: () => void }) | null = null

      const stream = useLiveStream<{ status: string }>({
        path: '/instances/ins_1/stream',
        initialAfter: 0,
        reconnectMs: 100,
        checkAuthOnError: false,
        createEventSource: (url) => {
          openedUrls.push(url)
          const mock: EventSourceLike & { emit: (id: string, data: unknown) => void; fail: () => void } = {
            readyState: 1,
            onopen: null,
            onmessage: null,
            onerror: null,
            addEventListener: () => {},
            removeEventListener: () => {},
            close: () => {},
            emit(id, data) {
              this.onmessage?.({ lastEventId: id, data: JSON.stringify(data) } as MessageEvent)
            },
            fail() {
              this.onerror?.(new Event('error'))
            },
          }
          currentMock = mock
          return mock
        },
      })

      expect(openedUrls).toEqual(['/api/v1/instances/ins_1/stream?after=0'])
      currentMock!.emit('7', { status: 'active' })
      expect(stream.lastEventId.value).toBe('7')
      expect(stream.lastEvent.value?.data).toEqual({ status: 'active' })

      // Simulate transient stream disconnect -> reconnect resumes from ?after=7
      currentMock!.fail()
      expect(stream.state.value).toBe('reconnecting')
      vi.advanceTimersByTime(150)
      expect(openedUrls).toEqual([
        '/api/v1/instances/ins_1/stream?after=0',
        '/api/v1/instances/ins_1/stream?after=7',
      ])
      stream.stop()
      expect(stream.state.value).toBe('closed')
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('bundled package licence inventory gate (Criterion 8)', () => {
  it('lists every runtime dependency in LICENSES.json and fails build verification when a package is missing or mismatched', () => {
    const inventory = readLicenseInventory(LICENSES_PATH)
    const runtimeDeps = collectRuntimePackagesFromManifest(FRONTEND_ROOT)
    expect(runtimeDeps.map((d) => d.name)).toContain('vue')
    expect(runtimeDeps.map((d) => d.name)).toContain('vue-router')
    expect(() => verifyBundledLicenses(runtimeDeps, inventory)).not.toThrow()

    // Missing package fails closed
    expect(() =>
      verifyBundledLicenses(
        [...runtimeDeps, { name: 'unlisted-pkg', version: '1.0.0', license: 'MIT' }],
        inventory,
      ),
    ).toThrow(/Missing from LICENSES\.json: unlisted-pkg@1\.0\.0/)

    // Version mismatch fails closed
    expect(() =>
      verifyBundledLicenses([{ name: 'vue-router', version: '9.9.9', license: 'MIT' }], inventory),
    ).toThrow(/Version\/licence mismatch/)

    // Unapproved licence fails closed
    expect(() =>
      verifyBundledLicenses(runtimeDeps, {
        schemaVersion: 1,
        packages: [...inventory.packages, { name: 'gpl-pkg', version: '1.0.0', license: 'GPL-3.0' }],
      }),
    ).toThrow(/unapproved licence/)
  })
})
