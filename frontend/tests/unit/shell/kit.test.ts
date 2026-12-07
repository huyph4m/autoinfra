import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createMemoryHistory, createRouter } from 'vue-router'
import { describe, expect, it } from 'vitest'
import {
  FileDropzone,
  FormField,
  LineChart,
  MeterBar,
  SettingsDirectory,
  ShellIcon,
  Sparkline,
  SplitButton,
  Tabs,
  TagInput,
  TreeView,
  WizardStepper,
  addTag,
  buildScale,
  filterSuggestions,
  flattenTree,
  formatBytes,
  hasEnteredData,
  latestPoint,
  linePath,
  meterModel,
  moveIndex,
  removeTag,
  screenFiles,
  treeKey,
  wizardBack,
  wizardNext,
} from '../../../src/shell'
import { navKeyFor, wizardStepStates } from '../../../src/shell/components/kit/kitLogic'

const render = (comp: object, props: Record<string, unknown> = {}, slots?: Record<string, () => unknown>) =>
  renderToString(createSSRApp({ render: () => h(comp as never, props, slots as never) }))

describe('wizard logic (c3)', () => {
  const steps = [
    { id: 'a', label: 'A', validate: () => (flag.ok ? '' : 'a_invalid') },
    { id: 'b', label: 'B' },
  ]
  const flag = { ok: false }
  it('refuses to advance past an invalid step and advances when valid', () => {
    const s0 = { index: 0, reached: 0, error: '' }
    const blocked = wizardNext(steps, s0)
    expect(blocked.index).toBe(0)
    expect(blocked.error).toBe('a_invalid')
    flag.ok = true
    const ok = wizardNext(steps, s0)
    expect(ok).toEqual({ index: 1, reached: 1, error: '' })
    // Back never validates and keeps `reached`
    flag.ok = false
    expect(wizardBack(ok)).toEqual({ index: 0, reached: 1, error: '' })
    expect(wizardBack(s0).index).toBe(0)
  })
  it('fails closed on an out-of-range index and stays on the last step', () => {
    expect(wizardNext(steps, { index: 9, reached: 0, error: '' }).error).toBe('wizard_invalid_step')
    expect(wizardNext(steps, { index: 1, reached: 1, error: '' }).index).toBe(1)
  })
  it('derives done / current / upcoming states', () => {
    expect(wizardStepStates(4, 2)).toEqual(['done', 'done', 'current', 'upcoming'])
    expect(wizardStepStates(0, 0)).toEqual([])
  })
  it('detects entered data', () => {
    expect(hasEnteredData({ a: '', b: ['  '], c: null })).toBe(false)
    expect(hasEnteredData({ a: '', b: ['x'] })).toBe(true)
    expect(hasEnteredData({ n: 0 })).toBe(true)
  })
  it('renders step header states with aria-current', async () => {
    const html = await render(WizardStepper, { steps, modelValue: 1 })
    expect(html).toContain('data-state="done"')
    expect(html).toContain('aria-current="step"')
    expect(html).toContain('Step 2 of 2: B')
    expect(html).toContain('tabindex="-1"')
  })
})

describe('keyboard helpers (c4)', () => {
  it('maps keys per orientation', () => {
    expect(navKeyFor('ArrowRight')).toBe('next')
    expect(navKeyFor('ArrowDown')).toBeNull()
    expect(navKeyFor('ArrowDown', 'vertical')).toBe('next')
    expect(navKeyFor('Home')).toBe('first')
  })
  it('moves with wrap and skips disabled', () => {
    expect(moveIndex(0, 'next', [false, true, false])).toBe(2)
    expect(moveIndex(2, 'next', [false, true, false])).toBe(0)
    expect(moveIndex(0, 'prev', [false, true, false])).toBe(2)
    expect(moveIndex(1, 'last', [false, false, true])).toBe(1)
    expect(moveIndex(0, 'first', [true, false])).toBe(1)
    expect(moveIndex(0, 'next', [true, true])).toBe(-1)
  })
  it('renders tabs roles and states', async () => {
    const html = await render(
      Tabs,
      { tabs: [{ id: 'a', label: 'A' }, { id: 'b', label: 'B' }], modelValue: 'b', label: 'x' },
      { b: () => 'body' },
    )
    expect(html).toContain('role="tablist"')
    expect(html.match(/aria-selected="true"/g)).toHaveLength(1)
    expect(html).toContain('tabindex="-1"')
    expect(html).toContain('role="tabpanel"')
  })
  it('renders SplitButton menu and primary controls with ARIA attributes', async () => {
    const html = await render(SplitButton, {
      label: 'New',
      actions: [
        { id: 'scenario', label: 'Scenario' },
        { id: 'blog', label: 'Blog', disabled: true },
      ],
    })
    expect(html).toContain('aria-haspopup="menu"')
    expect(html).toContain('role="menu"')
    expect(html).toContain('role="menuitem"')
    expect(html).toContain('data-testid="split-primary"')
  })
})

describe('tree (c4)', () => {
  const nodes = [
    { id: 'r', label: 'Root', status: 'ok' as const, children: [{ id: 'c1', label: 'C1' }, { id: 'c2', label: 'C2', children: [{ id: 'g', label: 'G' }] }] },
    { id: 'x', label: 'X' },
  ]
  it('flattens only expanded branches with level metadata', () => {
    expect(flattenTree(nodes, new Set()).map((r) => r.node.id)).toEqual(['r', 'x'])
    const rows = flattenTree(nodes, new Set(['r', 'c2']))
    expect(rows.map((r) => [r.node.id, r.level])).toEqual([['r', 1], ['c1', 2], ['c2', 2], ['g', 3], ['x', 1]])
    expect(rows[0].expanded).toBe(true)
    expect(rows[1].expanded).toBeNull()
  })
  it('arrow keys expand, collapse and move; Enter/Space activate', () => {
    const closed = flattenTree(nodes, new Set())
    const open = treeKey('ArrowRight', closed, 'r', new Set())
    expect(open.expanded.has('r')).toBe(true)
    const rows = flattenTree(nodes, open.expanded)
    expect(treeKey('ArrowRight', rows, 'r', open.expanded).focusId).toBe('c1')
    expect(treeKey('ArrowLeft', rows, 'c1', open.expanded).focusId).toBe('r')
    expect(treeKey('ArrowLeft', rows, 'r', open.expanded).expanded.has('r')).toBe(false)
    expect(treeKey('ArrowDown', rows, 'x', open.expanded).focusId).toBe('x')
    expect(treeKey('End', rows, 'r', open.expanded).focusId).toBe('x')
    expect(treeKey('Enter', rows, 'c1', open.expanded).activate).toBe(true)
    expect(treeKey(' ', rows, 'c1', open.expanded).activate).toBe(true)
    expect(treeKey('ArrowDown', [], null, new Set()).focusId).toBeNull()
  })
  it('renders tree roles, status dot and a single tab stop', async () => {
    const html = await render(TreeView, { nodes, label: 'T', expandedIds: ['r'] })
    expect(html).toContain('role="tree"')
    expect(html).toContain('role="treeitem"')
    expect(html).toContain('aria-expanded="true"')
    expect(html).toContain('data-status="ok"')
    expect(html.match(/tabindex="0"/g)).toHaveLength(1)
  })
})

describe('tag input logic and markup (c4)', () => {
  it('adds, dedupes case-insensitively, trims and caps', () => {
    expect(addTag(['a'], '  b  c ')).toEqual(['a', 'b c'])
    expect(addTag(['a'], 'A')).toEqual(['a'])
    expect(addTag(['a'], '   ')).toEqual(['a'])
    expect(addTag(['a'], 'b', 1)).toEqual(['a'])
    expect(removeTag(['a', 'b'], 'a')).toEqual(['b'])
  })
  it('filters suggestions', () => {
    expect(filterSuggestions(['alpha', 'beta', 'bravo'], ['Beta'], 'b')).toEqual(['bravo'])
    expect(filterSuggestions(['a', 'b'], [], '', 1)).toEqual(['a'])
  })
  it('renders chips with remove buttons and combobox', async () => {
    const html = await render(TagInput, { modelValue: ['x'], label: 'Tags', suggestions: ['y'] })
    expect(html).toContain('aria-label="Remove x"')
    expect(html).toContain('role="combobox"')
    expect(html).toContain('role="listbox"')
  })
})

describe('file dropzone screening (c1)', () => {
  const f = (name: string, size: number) => ({ name, size })
  it('checks sizes before accepting and runs the hook', () => {
    const res = screenFiles([f('a', 5), f('b', 50), f('c', 0), f('d', 6)], { maxBytes: 10, check: (x) => (x.name === 'd' ? 'nope' : null) })
    expect(res.accepted.map((x) => x.name)).toEqual(['a'])
    expect(res.rejected.map((x) => x.code)).toEqual(['file_too_large', 'file_empty', 'file_rejected'])
  })
  it('limits count, formats bytes, and renders FileDropzone', async () => {
    const res = screenFiles([f('a', 1), f('b', 1)], { maxFiles: 1 })
    expect(res.rejected[0].code).toBe('too_many_files')
    expect(formatBytes(2048)).toBe('2 KB')
    expect(formatBytes(5)).toBe('5 B')
    const html = await render(FileDropzone, { maxBytes: 1024 * 1024, label: 'Upload deck' })
    expect(html).toContain('Upload deck')
    expect(html).toContain('Maximum size 1 MB.')
  })
})

describe('charts (c1, c2)', () => {
  const pad = { l: 10, r: 10, t: 10, b: 10 }
  const pts = (n: number) => Array.from({ length: n }, (_, i) => ({ t: 1000 * (i + 1), v: i * 2 }))
  it('handles 0, 1 and many points', () => {
    const s0 = buildScale([{ id: 'a', label: 'a', points: [] }], 100, 50, pad)
    expect(linePath([], s0)).toBeNull()
    expect(Number.isFinite(s0.x(0))).toBe(true)
    const s1 = buildScale([{ id: 'a', label: 'a', points: pts(1) }], 100, 50, pad)
    expect(linePath(pts(1), s1)).toMatch(/^M50 /)
    const s9 = buildScale([{ id: 'a', label: 'a', points: pts(500) }], 100, 50, pad)
    expect(linePath(pts(500), s9)!.split('L')).toHaveLength(500)
  })
  it('latest point is the newest timestamp regardless of order, ignoring NaN', () => {
    expect(latestPoint([{ t: 5, v: 1 }, { t: 9, v: 7 }, { t: 2, v: 3 }, { t: 99, v: Number.NaN }])).toEqual({ t: 9, v: 7 })
    expect(latestPoint([])).toBeNull()
  })
  it('LineChart legend values equal data (including exact floats) and a table alternative exists', async () => {
    const html = await render(LineChart, {
      title: 'CPU',
      unit: '%',
      series: [
        { id: 'a', label: 'Host A', points: [{ t: 2, v: 40.375 }, { t: 1, v: 10 }] },
        { id: 'b', label: 'Host B', points: [] },
      ],
    })
    expect(html).toContain('data-value="40.375">40.375 %</strong>')
    expect(html).toContain('>—</strong>')
    expect(html).toContain('data-testid="chart-table"')
    expect(html).not.toContain('<canvas')
    expect(html).toContain('role="img"')
    const empty = await render(LineChart, { title: 'E', series: [] })
    expect(empty).toContain('No data')
    const one = await render(LineChart, { title: 'O', series: [{ id: 'a', label: 'A', points: [{ t: 1, v: 3 }] }] })
    expect(one).toContain('>3</strong>')
  })
  it('meter model: thresholds, marker, fail closed', () => {
    expect(meterModel(10, 100).level).toBe('ok')
    expect(meterModel(80, 100).level).toBe('warning')
    expect(meterModel(95, 100).level).toBe('danger')
    expect(meterModel(150, 100)).toMatchObject({ ratio: 1, over: true, level: 'danger' })
    expect(meterModel(1, 0).level).toBe('danger')
    expect(meterModel(Number.NaN, 10).level).toBe('danger')
    expect(meterModel(10, 100, { marker: 60 }).markerRatio).toBe(0.6)
    expect(meterModel(10, 100, { marker: 500 }).markerRatio).toBe(1)
    expect(meterModel(10, 100).markerRatio).toBeNull()
  })
  it('MeterBar and Sparkline render inline SVG and accessible table markup', async () => {
    const m = await render(MeterBar, { label: 'DS', used: 50, capacity: 200, unit: 'GB', marker: 100 })
    expect(m).toContain('role="meter"')
    expect(m).toContain('<svg')
    expect(m).not.toContain('<canvas')
    expect(m).toContain('50 GB of 200 GB (25%)')
    expect(m).toContain('data-testid="meter-marker"')
    expect(m).toContain('data-testid="meter-table"')
    const unknown = await render(MeterBar, { label: 'DS', used: 1, capacity: 0 })
    expect(unknown).toContain('Capacity unknown')
    const s0 = await render(Sparkline, { label: 'T', points: [] })
    expect(s0).toContain('T: no data')
    const s1 = await render(Sparkline, { label: 'T', points: [{ t: 1, v: 2 }] })
    expect(s1).toContain('latest 2')
    expect(s1).toContain('<circle')
    const many = await render(Sparkline, { label: 'T', points: pts(100) })
    expect(many).toContain('100 points')
  })
})

describe('FormField, SettingsDirectory, icons (c3, c1)', () => {
  it('associates label and control, shows help and error code, and redacts secret markers', async () => {
    const html = await render(
      FormField,
      { label: 'Name', id: 'nm', required: true, help: 'Help me', error: 'Bad', code: 'bad_name' },
      { default: (() => h('input', { id: 'nm' })) as () => unknown },
    )
    expect(html).toContain('for="nm"')
    expect(html).toContain('id="nm-help"')
    expect(html).toContain('id="nm-error"')
    expect(html).toContain('bad_name')
    expect(html).toContain('(required)')
    expect(html.indexOf('<label')).toBeLessThan(html.indexOf('<input'))
    expect(html.indexOf('<input')).toBeLessThan(html.indexOf('Help me'))

    const leaked = await render(FormField, {
      label: 'Key',
      id: 'k',
      error: 'failed: -----BEGIN RSA PRIVATE KEY----- SECRET_MARKER_T69',
      errorCode: 'bad_key',
    })
    expect(leaked).toContain('bad_key')
    expect(leaked).not.toContain('SECRET_MARKER_T69')
  })
  it('SettingsDirectory renders title, description and links', async () => {
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:p(.*)*', component: { render: () => null } }] })
    await router.push('/')
    const app = createSSRApp({
      render: () => h(SettingsDirectory, { title: 'Virtualization', description: 'desc', icon: 'virtualization', links: [{ id: 'a', label: 'A', to: '/a' }] }),
    })
    app.use(router)
    const html = await renderToString(app)
    expect(html).toContain('Virtualization')
    expect(html).toContain('desc')
    expect(html).toContain('href="/a"')
    expect(html).toContain('<h2')
  })
  it('new icons render distinct paths and unknown names fall back', async () => {
    const names = ['settings', 'virtualization', 'host', 'datastore', 'vm', 'blog', 'presentation', 'video']
    const ds = new Set<string>()
    for (const name of names) {
      const html = await render(ShellIcon, { name })
      ds.add(/ d="([^"]+)"/.exec(html)![1])
    }
    expect(ds.size).toBe(names.length)
    const fallback = await render(ShellIcon, { name: 'nope' })
    expect(ds.has(/ d="([^"]+)"/.exec(fallback)![1])).toBe(false)
  })
})
