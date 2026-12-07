import { computed, createApp, defineComponent, h, ref } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import {
  ConfirmHost,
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
} from '../../../src/shell'
import '../../../src/styles.css'

const T0 = Date.UTC(2026, 0, 1)
const many = Array.from({ length: 60 }, (_, i) => ({ t: T0 + i * 60000, v: 10 + ((i * 7) % 23) }))
const ICONS = ['settings', 'virtualization', 'host', 'datastore', 'vm', 'blog', 'presentation', 'video']

const App = defineComponent({
  setup() {
    const name = ref('')
    const step = ref(0)
    const wizardLog = ref('idle')
    const tab = ref('one')
    const tags = ref<string[]>(['alpha'])
    const picked = ref<string[]>([])
    const rejected = ref<string[]>([])
    const action = ref('')
    const selected = ref<string | null>(null)
    const nodes = [
      { id: 'dc', label: 'Datacenter', status: 'ok' as const, statusLabel: 'healthy', children: [
        { id: 'cl', label: 'Cluster A', status: 'warning' as const, statusLabel: 'degraded', children: [{ id: 'h1', label: 'esxi-01', status: 'ok' as const, statusLabel: 'healthy' }] },
        { id: 'ds', label: 'Datastore 1', status: 'danger' as const, statusLabel: 'full' },
      ] },
    ]
    const wsteps = computed(() => [
      { id: 'basics', label: 'Basics', validate: () => (name.value.trim() ? '' : 'name_required') },
      { id: 'review', label: 'Review' },
    ])
    return () =>
      h('main', { id: 'kit-root' }, [
        h('h1', 'Shell kit harness'),
        h(ConfirmHost),
        h('section', { 'aria-label': 'Wizard' }, [
          h(WizardStepper, { steps: wsteps.value, data: { name: name.value }, modelValue: step.value, 'onUpdate:modelValue': (v: number) => (step.value = v), onFinish: () => (wizardLog.value = 'finished'), onCancel: () => (wizardLog.value = 'cancelled') }, {
            basics: () => h(FormField, { label: 'Name', required: true, help: 'Display name' }, { default: (s: { id: string; describedby?: string }) => h('input', { id: s.id, class: 'cr-input', 'aria-describedby': s.describedby, value: name.value, onInput: (e: Event) => (name.value = (e.target as HTMLInputElement).value) }) }),
            review: () => h('p', { 'data-testid': 'review-name' }, name.value),
          }),
          h('p', { 'data-testid': 'wizard-log' }, wizardLog.value),
        ]),
        h(FormField, { label: 'Port', error: 'Must be numeric', errorCode: 'invalid_port' }, { default: (s: { id: string; describedby?: string }) => h('input', { id: s.id, class: 'cr-input invalid', 'aria-invalid': 'true', 'aria-describedby': s.describedby }) }),
        h(Tabs, { tabs: [{ id: 'one', label: 'One' }, { id: 'two', label: 'Two' }, { id: 'three', label: 'Three', disabled: true }], modelValue: tab.value, label: 'Demo tabs', 'onUpdate:modelValue': (v: string) => (tab.value = v) }, { one: () => 'Panel one', two: () => 'Panel two' }),
        h(TreeView, { nodes, label: 'Inventory', selectedId: selected.value, onSelect: (id: string) => (selected.value = id) }),
        h('p', { 'data-testid': 'tree-selected' }, selected.value ?? 'none'),
        h('label', { for: 'tags-in', class: 'cr-kit-field-label' }, 'Tags'),
        h(TagInput, { modelValue: tags.value, suggestions: ['alpha', 'beta', 'gamma', 'bravo'], label: 'Tags', inputId: 'tags-in', 'onUpdate:modelValue': (v: string[]) => (tags.value = v) }),
        h(SplitButton, { label: 'Save', actions: [{ id: 'draft', label: 'Save draft' }, { id: 'off', label: 'Disabled', disabled: true }, { id: 'copy', label: 'Save copy' }], onSelect: (id: string) => (action.value = id), onPrimary: () => (action.value = 'primary') }),
        h('p', { 'data-testid': 'split-log' }, action.value || 'none'),
        h(FileDropzone, { multiple: true, maxBytes: 10, onFiles: (f: File[]) => (picked.value = f.map((x) => x.name)), onRejected: (r: { code: string }[]) => (rejected.value = r.map((x) => x.code)) }),
        h('p', { 'data-testid': 'drop-log' }, `${picked.value.join(',')}|${rejected.value.join(',')}`),
        h(LineChart, { title: 'CPU usage', unit: '%', series: [{ id: 'a', label: 'Host A', points: many }, { id: 'b', label: 'Host B', points: [{ t: T0, v: 5 }] }, { id: 'c', label: 'Host C', points: [] }] }),
        h(LineChart, { title: 'Empty chart', series: [] }),
        h(MeterBar, { label: 'Datastore', used: 80, capacity: 100, unit: 'GB', marker: 60, markerLabel: 'Provisioned' }),
        h(MeterBar, { label: 'Memory', used: 30, capacity: 100, unit: 'GB' }),
        h(Sparkline, { label: 'Trend', points: many }),
        h(SettingsDirectory, { title: 'Virtualization', description: 'Monitoring and platforms', icon: 'virtualization', links: [{ id: 'a', label: 'Platforms', to: '/a' }, { id: 'b', label: 'Polling', to: '/b' }, { id: 'c', label: 'Thresholds', to: '/c' }, { id: 'd', label: 'History', to: '/d' }] }),
        h('div', { id: 'icons' }, ICONS.map((n) => h(ShellIcon, { key: n, name: n, size: 20 }))),
      ])
  },
})

const app = createApp(App)
app.use(createRouter({ history: createMemoryHistory(), routes: [{ path: '/:p(.*)*', component: { render: () => null } }] }))
app.mount('#app')
