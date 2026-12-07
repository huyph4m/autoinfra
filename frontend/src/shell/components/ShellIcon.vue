<script setup lang="ts">
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    name?: string
    size?: number
  }>(),
  {
    name: 'overview',
    size: 18,
  },
)

const PATHS: Record<string, string> = {
  brand: 'M12 2L3 7v10l9 5 9-5V7l-9-5zm0 4.2l5 2.8v6l-5 2.8-5-2.8V9l5-2.8z',
  overview: 'M3 4h8v7H3V4zm10 0h8v4h-8V4zM3 13h8v7H3v-7zm10-3h8v10h-8V10z',
  dashboard: 'M3 4h8v7H3V4zm10 0h8v4h-8V4zM3 13h8v7H3v-7zm10-3h8v10h-8V10z',
  scenarios: 'M4 5h16M4 12h16M4 19h10M18 16l3 3-3 3',
  designer: 'M5 6a2 2 0 100 4 2 2 0 000-4zm14 8a2 2 0 100 4 2 2 0 000-4zM5 14a2 2 0 100 4 2 2 0 000-4zM7 8h5a3 3 0 013 3v3a3 3 0 003 3M7 16h6',
  instances: 'M4 6h16v4H4V6zm0 8h16v4H4v-4zm3-6h.01M7 16h.01',
  knowledge: 'M4 5a2 2 0 012-2h12v18H6a2 2 0 01-2-2V5zm4 3h8m-8 4h8m-8 4h5',
  operations: 'M12 3l8 4v5c0 5-3.5 8.5-8 9-4.5-.5-8-4-8-9V7l8-4zm-2.5 9l2 2 3.5-4',
  runs: 'M8 5l11 7-11 7V5z',
  testcases: 'M9 5h10M9 12h10M9 19h10M4 5l1.5 1.5L8 4M4 12l1.5 1.5L8 11M4 19l1.5 1.5L8 18',
  evidence: 'M6 3h9l4 4v14H6V3zm8 1v4h4M9 13l2 2 4-4',
  poc: 'M12 2l3 6 6 .9-4.3 4.2 1 6-5.7-3-5.7 3 1-6L3 8.9 9 8l3-6z',
  admin: 'M12 8.5a3.5 3.5 0 100 7 3.5 3.5 0 000-7zM19.4 15a1.7 1.7 0 00.3 1.8l.1.1a2 2 0 11-2.8 2.8l-.1-.1a1.7 1.7 0 00-1.8-.3 1.7 1.7 0 00-1 1.5V21a2 2 0 11-4 0v-.2a1.7 1.7 0 00-1-1.5 1.7 1.7 0 00-1.8.3l-.1.1a2 2 0 11-2.8-2.8l.1-.1a1.7 1.7 0 00.3-1.8 1.7 1.7 0 00-1.5-1H3a2 2 0 110-4h.2a1.7 1.7 0 001.5-1 1.7 1.7 0 00-.3-1.8l-.1-.1a2 2 0 112.8-2.8l.1.1a1.7 1.7 0 001.8.3h.1a1.7 1.7 0 001-1.5V3a2 2 0 114 0v.2a1.7 1.7 0 001 1.5 1.7 1.7 0 001.8-.3l.1-.1a2 2 0 112.8 2.8l-.1.1a1.7 1.7 0 00-.3 1.8v.1a1.7 1.7 0 001.5 1H21a2 2 0 110 4h-.2a1.7 1.7 0 00-1.4 1z',
  users: 'M16 21v-2a4 4 0 00-4-4H6a4 4 0 00-4 4v2m7-10a4 4 0 100-8 4 4 0 000 8zm13 10v-2a4 4 0 00-3-3.87m-3-12a4 4 0 010 7.75',
  roles: 'M12 3l8 4v5c0 5-3.5 8.5-8 9-4.5-.5-8-4-8-9V7l8-4z',
  connections: 'M10 13a5 5 0 007.54.54l3-3a5 5 0 00-7.07-7.07l-1.72 1.71M14 11a5 5 0 00-7.54-.54l-3 3a5 5 0 007.07 7.07l1.71-1.71',
  integrations: 'M4 12h4l2.5-6 3 12 2.5-6H20',
  definitions: 'M12 2l9 4.5v11L12 22l-9-4.5v-11L12 2zm0 9.5l8.5-4.2M12 11.5V22m0-10.5L3.5 7.3',
  vpn: 'M12 11V7a4 4 0 10-8 0v4m-1 0h10v9H3v-9zm14-3a5 5 0 015 5m-5-1a1 1 0 011 1',
  audit: 'M9 4h10v16H5V8l4-4zm0 0v4H5m4 4h6m-6 4h6',
  search: 'M11 4a7 7 0 104.9 12l4.3 4.3M11 4a7 7 0 014.9 12',
  filter: 'M4 5h16l-6 7v6l-4-2v-4L4 5z',
  sort: 'M8 5v14m0-14L5 8m3-3l3 3m5 11V5m0 14l-3-3m3 3l3-3',
  'sort-asc': 'M12 19V5m0 0l-5 5m5-5l5 5',
  'sort-desc': 'M12 5v14m0 0l-5-5m5 5l5-5',
  plus: 'M12 5v14M5 12h14',
  check: 'M5 13l4 4L19 7',
  warning: 'M12 3L2 20h20L12 3zm0 6v5m0 3.5h.01',
  error: 'M12 3a9 9 0 100 18 9 9 0 000-18zm0 5v5m0 3.5h.01',
  info: 'M12 3a9 9 0 100 18 9 9 0 000-18zm0 8v5m0-8h.01',
  close: 'M6 6l12 12M18 6L6 18',
  'chevron-left': 'M15 18l-6-6 6-6',
  'chevron-right': 'M9 18l6-6-6-6',
  'chevron-down': 'M6 9l6 6 6-6',
  logout: 'M9 21H5a2 2 0 01-2-2V5a2 2 0 012-2h4m7 14l5-5-5-5m5 5H9',
  sun: 'M12 8a4 4 0 100 8 4 4 0 000-8zm0-6v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32l1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32l1.41-1.41',
  moon: 'M21 12.79A9 9 0 1111.21 3 7 7 0 0021 12.79z',
  lock: 'M7 11V7a5 5 0 0110 0v4M5 11h14v10H5V11z',
  key: 'M15 7a4 4 0 10-3.8 5.2L5 18.4V21h3v-2h2v-2l2.2-2.2A4 4 0 0015 7z',
  refresh: 'M20 11a8 8 0 10-2.3 5.7M20 4v7h-7',
  trash: 'M4 7h16m-10 4v6m4-6v6M6 7l1 13h10l1-13M9 7V4h6v3',
  settings: 'M4 6h10m4 0h2M4 12h4m4 0h8M4 18h10m4 0h2M16 4v4M10 10v4M16 16v4',
  virtualization: 'M12 3l8 4.5v9L12 21l-8-4.5v-9L12 3zm0 9l8-4.5M12 12L4 7.5M12 12v9',
  host: 'M4 4h16v6H4V4zm0 10h16v6H4v-6zM7 7h.01M7 17h.01M11 7h6m-6 10h6',
  datastore: 'M5 6c0-1.7 3.1-3 7-3s7 1.3 7 3-3.1 3-7 3-7-1.3-7-3zm0 0v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3',
  vm: 'M3 5h18v11H3V5zm6 15h6m-3-4v4M8 9l2 2-2 2m4 0h3',
  blog: 'M5 3h10l4 4v14H5V3zm9 1v4h4M8 12h8M8 16h8M8 8h3',
  presentation: 'M3 4h18M5 4v11h14V4M12 15v5m-4 0h8M9 11l2-3 2 2 2-3',
  video: 'M3 6h12v12H3V6zm12 4l6-3v10l-6-3',
  tenant: 'M4 21V5a2 2 0 012-2h8a2 2 0 012 2v16M16 10h3a1 1 0 011 1v10M8 7h4m-4 4h4m-4 4h4',
}

const d = computed(() => PATHS[props.name] ?? PATHS.overview)
</script>

<template>
  <svg
    :width="props.size"
    :height="props.size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.85"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
    focusable="false"
  >
    <path :d="d" />
  </svg>
</template>
