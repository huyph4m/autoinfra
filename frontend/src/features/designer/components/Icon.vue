<script setup lang="ts">
// Original stroke icons (24x24 grid), one per node type / UI action.
import { computed } from 'vue'

const props = defineProps<{ name: string; size?: number }>()

const PATHS: Record<string, string> = {
  vm: 'M4 5h16v10H4zM9 19h6M12 15v4',
  container: 'M3 8l9-4 9 4v8l-9 4-9-4zM3 8l9 4 9-4M12 12v8',
  network: 'M4 12h16M12 4v16M5 5l14 14',
  router: 'M4 14h16v5H4zM8 14V9M12 14V6M16 14V9M7 17h.01M11 17h.01',
  switch: 'M3 8h18v8H3zM7 12h.01M11 12h.01M15 12h.01M19 12h.01',
  security_appliance: 'M12 3l8 3v6c0 4.5-3.2 7.8-8 9-4.8-1.2-8-4.5-8-9V6zM9 12l2 2 4-4',
  traffic_source: 'M3 12h12M11 7l5 5-5 5M19 6v12',
  target_workload: 'M12 4a8 8 0 100 16 8 8 0 000-16zM12 8a4 4 0 100 8 4 4 0 000-8zM12 11.5h.01',
  sensor: 'M5 19a10 10 0 010-14M8.5 16a5 5 0 010-8M12 12h.01M19 5a10 10 0 010 14M15.5 8a5 5 0 010 8',
  collector: 'M4 6h16M4 12h16M4 18h16M16 4v4M10 10v4M14 16v4',
  access_gateway: 'M5 11V8a7 7 0 0114 0v3M4 11h16v9H4zM12 15v2',
  jump_host: 'M4 17l5-5-5-5M12 19h8',
  database: 'M5 6c0-1.7 3.1-3 7-3s7 1.3 7 3-3.1 3-7 3-7-1.3-7-3zM5 6v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3',
  endpoint: 'M3 5h18v11H3zM8 20h8M12 16v4',
  external_enclave: 'M12 3a9 9 0 100 18 9 9 0 000-18zM3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18',
  plus: 'M12 5v14M5 12h14',
  search: 'M11 4a7 7 0 100 14 7 7 0 000-14zM20 20l-4-4',
  save: 'M5 4h12l3 3v13H5zM8 4v5h8V4M8 20v-6h8v6',
  check: 'M5 12l5 5 9-10',
  play: 'M7 5l12 7-12 7z',
  undo: 'M9 7L4 12l5 5M4 12h10a6 6 0 010 12',
  redo: 'M15 7l5 5-5 5M20 12H10a6 6 0 000 12',
  trash: 'M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13',
  copy: 'M8 8h11v12H8zM5 16V4h11',
  note: 'M5 4h14v11l-5 5H5zM14 20v-5h5',
  fit: 'M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5',
  alert: 'M12 4l9 16H3zM12 10v4M12 17h.01',
  close: 'M6 6l12 12M18 6L6 18',
  grid: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z',
  history: 'M4 12a8 8 0 108-8M4 4v5h5M12 8v4l3 2',
  file: 'M6 3h9l4 4v14H6zM14 3v5h5',
  open: 'M3 7h7l2 2h9v10H3z',
  user: 'M12 4a4 4 0 100 8 4 4 0 000-8zM4 20c0-4 4-6 8-6s8 2 8 6',
  gear: 'M12 9a3 3 0 100 6 3 3 0 000-6zM12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M18.4 5.6l-2.1 2.1M7.7 16.3l-2.1 2.1',
  keyboard: 'M3 6h18v12H3zM7 10h.01M11 10h.01M15 10h.01M7 14h10',
  rocket: 'M14 4c3.5 0 6 2.5 6 6-2 4-5.5 7-10 8l-4-4c1-4.5 4-8 8-10zM9 15l-4 5 5-4M14.5 9.5h.01',
  pause: 'M8 5h3v14H8zM13 5h3v14h-3z',
  refresh: 'M20 11a8 8 0 10-2.3 5.7M20 4v7h-7',
  clock: 'M12 4a8 8 0 100 16 8 8 0 000-16zM12 8v4l3 2',
  list: 'M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01',
  stop: 'M6 6h12v12H6z',
}

const d = computed(() => PATHS[props.name] ?? PATHS.vm)
</script>

<template>
  <svg
    :width="size ?? 18"
    :height="size ?? 18"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.7"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
  >
    <path :d="d" />
  </svg>
</template>
