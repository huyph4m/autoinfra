/**
 * Original inline-SVG icon set (A2/A3, UX-AUDIT §9.7): 24-unit grid, round caps and joins,
 * stroked with `currentColor`. Rendered by `Icon.vue` with a non-scaling 1.5 px (16 px icons)
 * or 1.75 px (20 px icons) stroke. One registry serves the shell, features and the designer.
 */

const circle = (cx: number, cy: number, r: number) =>
  `M${cx - r} ${cy}a${r} ${r} 0 1 0 ${r * 2} 0a${r} ${r} 0 1 0 ${-r * 2} 0z`

const GEAR = `${circle(12, 12, 3)}M12 3v2.5M12 18.5V21M3 12h2.5M18.5 12H21M5.6 5.6l1.8 1.8M16.6 16.6l1.8 1.8M18.4 5.6l-1.8 1.8M7.4 16.6l-1.8 1.8`
const RACK = 'M4 5h16v6H4zM4 13h16v6H4zM7.5 8h.01M7.5 16h.01M11 8h5M11 16h5'
const KEY = `${circle(8, 15, 4)}M11 12l8-8M16 7l2.5 2.5M14 9l1.5 1.5`
const SHIELD = 'M12 3l7.5 3v5.5c0 4.5-3.2 8.2-7.5 9.5-4.3-1.3-7.5-5-7.5-9.5V6L12 3z'
const LAYERS = 'M12 4l8 4-8 4-8-4 8-4zM4 12l8 4 8-4M4 16l8 4 8-4'
const RANGE = `${circle(12, 7, 3)}${circle(7, 15, 3)}${circle(17, 15, 3)}M10.5 9.5L8.5 12.5M13.5 9.5l2 3M10 15h4`
const FLASK = 'M9 3h6M10 3v6l-5 9a2 2 0 0 0 1.7 3h10.6a2 2 0 0 0 1.7-3l-5-9V3M7.5 14h9'
const PLAY_CIRCLE = `${circle(12, 12, 9)}M10 8.5v7l5.5-3.5L10 8.5z`
const CLIPBOARD = 'M8 4h8v3H8zM8 5.5H6v15.5h12V5.5h-2M9 14l2 2 4-4'
const PLUG = 'M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0V8zM12 17v4'
const LINK = 'M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1'
const BOOK = 'M4 5.5C6.5 4 9.5 4 12 6c2.5-2 5.5-2 8-.5V19c-2.5-1.5-5.5-1.5-8 .5-2.5-2-5.5-2-8-.5V5.5zM12 6v13.5'
const STAMP = 'M9.5 4.5a2.5 2.5 0 0 1 5 0c0 1.6-1 2.6-1 4.5V11h4.5A2 2 0 0 1 20 13v2H4v-2a2 2 0 0 1 2-2h4.5V9c0-1.9-1-2.9-1-4.5zM5 19h14'
const PACKAGE = 'M12 3l8 4.5v9L12 21l-8-4.5v-9L12 3zM4 7.5l8 4.5 8-4.5M12 12v9'
const BUILDING = 'M5 21V5a1 1 0 0 1 1-1h8a1 1 0 0 1 1 1v16M15 10h3a1 1 0 0 1 1 1v10M3 21h18M8.5 8h3M8.5 12h3M8.5 16h3'
const CYLINDER = 'M5 6c0-1.7 3.1-3 7-3s7 1.3 7 3-3.1 3-7 3-7-1.3-7-3zM5 6v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3'
const SCREEN = 'M4 5h16v11H4zM9 20h6M12 16v4'
const SWITCH = 'M9 4h6v5H9zM4 15h6v5H4zM14 15h6v5h-6zM12 9v3M7 15v-3h10v3'
const FILE = 'M6 3h8l4 4v14H6zM14 3v4h4'
const PULSE = 'M3 12h3l2-6 4 12 2-6h7'
const TARGET = `${circle(12, 12, 8)}${circle(12, 12, 4)}M12 11.5h.01`
const BROADCAST = 'M5 19a10 10 0 0 1 0-14M8.5 16a5 5 0 0 1 0-8M12 12h.01M19 5a10 10 0 0 1 0 14M15.5 8a5 5 0 0 1 0 8'
const BOX = 'M4 5h16v4H4zM5.5 9v10h13V9M10 13h4'
const PROMPT = 'M4 17l5-5-5-5M12 19h8'
const GLOBE = `${circle(12, 12, 9)}M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18`
const CORNERS = 'M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5'
const TRIANGLE = 'M12 4l9 16H3l9-16zM12 10v4M12 17h.01'
const ARC = 'M12 4a8 8 0 1 0 8 8'

export const ICON_PATHS: Readonly<Record<string, string>> = {
  // Brand and navigation
  brand: 'M12 3l7.5 4.3v9.4L12 21l-7.5-4.3V7.3L12 3zM12 8l3.5 2v4L12 16l-3.5-2v-4L12 8z',
  home: 'M4 10.5L12 4l8 6.5V20h-5.5v-5.5h-5V20H4v-9.5z',
  overview: 'M4 4h7v7H4zM13 4h7v4h-7zM4 13h7v7H4zM13 10h7v10h-7z',
  dashboard: 'M4 4h7v7H4zM13 4h7v4h-7zM4 13h7v7H4zM13 10h7v10h-7z',
  scenarios: LAYERS,
  layers: LAYERS,
  designer: 'M4 5h6v5H4zM14 14h6v5h-6zM10 7.5h2.5a2 2 0 0 1 2 2V14',
  catalog: 'M5 4v16M9 4v16M13 4.5l4.5 15M18.5 4.5L20 9',
  ranges: RANGE,
  instances: RANGE,
  reservations: 'M4 6h16v14H4zM4 10h16M8 3v4M16 3v4M15 14v2.5l1.5 1',
  access: KEY,
  vpn: KEY,
  key: KEY,
  testcases: FLASK,
  flask: FLASK,
  runs: PLAY_CIRCLE,
  'play-circle': PLAY_CIRCLE,
  evidence: 'M6 3h8l4 4v14H6zM14 3v4h4M9 14l2 2 4-4',
  poc: CLIPBOARD,
  operations: CLIPBOARD,
  virtualization: RACK,
  server: RACK,
  host: 'M5 4h14v16H5zM5 9h14M5 14h14M8 6.5h.01M8 11.5h.01M8 16.5h.01',
  integrations: PLUG,
  plug: PLUG,
  connections: LINK,
  link: LINK,
  knowledge: BOOK,
  book: BOOK,
  approvals: STAMP,
  stamp: STAMP,
  audit: 'M7 4h11v13a3 3 0 0 1-3 3H6a2 2 0 0 1-2-2v-2h11v2a2 2 0 0 0 2 2M7 4a2 2 0 0 0-2 2v10M10 8h5M10 12h5',
  users: `${circle(9, 8, 3.5)}M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6M15.5 4.8a3.5 3.5 0 0 1 0 6.4M17.5 14.3c2 .8 3.5 2.9 3.5 5.7`,
  user: `${circle(12, 8, 4)}M4 20c0-4 3.6-6.5 8-6.5s8 2.5 8 6.5`,
  roles: SHIELD,
  shield: SHIELD,
  'shield-check': `${SHIELD}M9 12l2 2 4-4`,
  settings: GEAR,
  gear: GEAR,
  admin: GEAR,
  definitions: PACKAGE,
  package: PACKAGE,
  tenant: BUILDING,
  building: BUILDING,
  datastore: CYLINDER,
  database: CYLINDER,
  vm: SCREEN,
  endpoint: SCREEN,
  monitor: SCREEN,
  cluster: 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z',
  datacenter: 'M5 21V4h14v17M3 21h18M8.5 7.5h2M13.5 7.5h2M8.5 11h2M13.5 11h2M10 21v-5h4v5',
  network: SWITCH,
  switch: SWITCH,
  portgroup: 'M5 9a7 7 0 0 1 14 0M8 9a4 4 0 0 1 8 0M7 13h10v7H7zM10 16v1M14 16v1',
  subnet: 'M4 6h16M4 12h16M4 18h16M8 4v4M14 10v4M10 16v4',
  blog: `${FILE}M9 12h6M9 16h6M9 8h2`,
  file: FILE,
  presentation: 'M3 4h18M5 4v11h14V4M12 15v5M8 20h8M9 11l2-2.5 2 1.5 2-3',
  video: 'M3 6h12v12H3zM15 10l6-3v10l-6-3',

  // Designer node roles (A2)
  container: 'M3 8l9-4 9 4v8l-9 4-9-4V8zM3 8l9 4 9-4M12 12v8',
  router: 'M4 14h16v5H4zM8 14V9M12 14V6M16 14V9M7.5 16.5h.01M11 16.5h.01',
  security_appliance: SHIELD,
  traffic_source: PULSE,
  activity: PULSE,
  target_workload: TARGET,
  target: TARGET,
  sensor: BROADCAST,
  live: BROADCAST,
  collector: BOX,
  archive: BOX,
  access_gateway: 'M6 11V8a6 6 0 0 1 12 0v3M5 11h14v9H5zM12 15v2',
  lock: 'M7 11V8a5 5 0 0 1 10 0v3M5 11h14v10H5zM12 15v2',
  jump_host: PROMPT,
  terminal: PROMPT,
  external_enclave: GLOBE,
  globe: GLOBE,

  // Actions
  search: `${circle(11, 11, 6.5)}M16 16l4 4`,
  filter: 'M4 6h16M7 12h10M10 18h4',
  sort: 'M8 5v14M5 8l3-3 3 3M16 19V5M13 16l3 3 3-3',
  'sort-asc': 'M12 19V5M7 10l5-5 5 5',
  'sort-desc': 'M12 5v14M7 14l5 5 5-5',
  'arrow-up': 'M12 19V5M7 10l5-5 5 5',
  'arrow-down': 'M12 5v14M7 14l5 5 5-5',
  'arrow-right': 'M5 12h14M14 7l5 5-5 5',
  plus: 'M12 5v14M5 12h14',
  minus: 'M5 12h14',
  close: 'M6 6l12 12M18 6L6 18',
  check: 'M5 12.5l4.5 4.5L19 7.5',
  'chevron-left': 'M15 18l-6-6 6-6',
  'chevron-right': 'M9 18l6-6-6-6',
  'chevron-down': 'M6 9l6 6 6-6',
  'chevron-up': 'M6 15l6-6 6 6',
  more: 'M5.5 12h.01M12 12h.01M18.5 12h.01',
  'more-vertical': 'M12 5.5v.01M12 12v.01M12 18.5v.01',
  logout: 'M9 20H5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h4M15 16l4-4-4-4M19 12H9',
  refresh: 'M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7',
  trash: 'M4 7h16M10 7V4h4v3M6.5 7l1 13h9l1-13M10 11v5M14 11v5',
  edit: 'M4 20h4L19 9l-4-4L4 16v4zM13.5 6.5l4 4',
  copy: 'M8 8h12v12H8zM16 8V4H4v12h4',
  download: 'M12 4v11M7 10l5 5 5-5M4 20h16',
  upload: 'M12 15V4M7 9l5-5 5 5M4 20h16',
  external: 'M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5',
  save: 'M5 4h11l3 3v13H5zM8 4v5h7V4M8 20v-6h8v6',
  play: 'M7 5l12 7-12 7V5z',
  pause: 'M8 5h3v14H8zM13 5h3v14h-3z',
  stop: 'M6 6h12v12H6z',
  undo: 'M9 7L4 12l5 5M4 12h11a5 5 0 0 1 0 10h-2',
  redo: 'M15 7l5 5-5 5M20 12H9a5 5 0 0 0 0 10h2',
  note: 'M5 4h14v10l-6 6H5zM13 20v-6h6',
  fit: CORNERS,
  maximize: CORNERS,
  grid: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z',
  history: 'M4 12a8 8 0 1 0 2.3-5.7M4 4v5h5M12 8v4l3 2',
  open: 'M3 7V5a1 1 0 0 1 1-1h5l2 2h8a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V7z',
  keyboard: 'M3 6h18v12H3zM7 10h.01M11 10h.01M15 10h.01M7 14h10',
  rocket: 'M14 4c3.5 0 6 2.5 6 6-2 4-5.5 7-10 8l-4-4c1-4.5 4-8 8-10zM9 15l-4.5 4.5M6 12l-2 1M12 18l-1 2M14.5 9.5h.01',
  clock: `${circle(12, 12, 8.5)}M12 7.5V12l3 2`,
  list: 'M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01',
  pointer: 'M5 4l14 6-6 2-2 6L5 4z',
  hand: 'M8 13V6a1.5 1.5 0 0 1 3 0v5M11 11V4.5a1.5 1.5 0 0 1 3 0V11M14 11V6a1.5 1.5 0 0 1 3 0v8a6 6 0 0 1-6 6h-1a6 6 0 0 1-4.8-2.4L3.5 15a1.5 1.5 0 0 1 2.3-1.9L8 15',
  'add-node': 'M4 4h16v16H4zM12 8v8M8 12h8',
  connect: 'M6 18c0-6 6-12 12-12M4 18h4M6 16v4M16 6h4M18 4v4',
  'zoom-in': `${circle(11, 11, 6.5)}M16 16l4 4M8.5 11h5M11 8.5v5`,
  'zoom-out': `${circle(11, 11, 6.5)}M16 16l4 4M8.5 11h5`,
  split: 'M6 3v6a3 3 0 0 0 3 3h6a3 3 0 0 1 3 3v6M18 3v6a3 3 0 0 1-3 3',
  wand: 'M4 20L15 9M13 7l4 4M17 3v3M20 6h-3M19 11v2M12 3h2',
  scan: `${circle(12, 12, 8.5)}${circle(12, 12, 4.5)}M12 12l5-5`,
  eye: `M2.5 12s3.5-6.5 9.5-6.5S21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z${circle(12, 12, 3)}`,
  wrench: 'M15 4a5 5 0 0 0-4.6 7L4 17.4 6.6 20l6.4-6.4A5 5 0 0 0 20 9l-3 3-3-3 3-3a5 5 0 0 0-2-2z',
  'panel-left': 'M4 4h16v16H4zM9 4v16M15 10l-2 2 2 2',
  'panel-right': 'M4 4h16v16H4zM9 4v16M13 10l2 2-2 2',
  command: 'M9 6a3 3 0 1 0-3 3h12a3 3 0 1 0-3-3v12a3 3 0 1 0 3-3H6a3 3 0 1 0 3 3V6z',
  inbox: 'M4 13l2.5-8h11l2.5 8v6H4v-6zM4 13h5l1 2h4l1-2h5',
  help: `${circle(12, 12, 9)}M9.5 9.5a2.5 2.5 0 0 1 4.9.7c0 1.8-2.4 2.3-2.4 3.8M12 17h.01`,
  jobs: ARC,
  spinner: ARC,
  sun: `${circle(12, 12, 4)}M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.3 5.3l1.4 1.4M17.3 17.3l1.4 1.4M5.3 18.7l1.4-1.4M17.3 6.7l1.4-1.4`,
  moon: 'M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z',
  density: 'M4 6h16M4 10h16M4 14h16M4 18h16',
  hatch: 'M4 20L20 4M4 14L14 4M10 20L20 10',
  cpu: 'M7 7h10v10H7zM10 10h4v4h-4zM10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4',
  gauge: 'M4.5 17a8.5 8.5 0 1 1 15 0M12 13l3.5-4',
  unlink: 'M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7M4 4l16 16',

  // Status glyphs (§9.9)
  'check-circle': `${circle(12, 12, 8.5)}M8.5 12.2l2.3 2.3 4.7-4.8`,
  'x-circle': `${circle(12, 12, 8.5)}M9.2 9.2l5.6 5.6M14.8 9.2l-5.6 5.6`,
  'x-octagon': 'M8.3 3.5h7.4l4.8 4.8v7.4l-4.8 4.8H8.3l-4.8-4.8V8.3L8.3 3.5zM9.5 9.5l5 5M14.5 9.5l-5 5',
  'alert-triangle': TRIANGLE,
  alert: TRIANGLE,
  warning: TRIANGLE,
  error: `${circle(12, 12, 8.5)}M12 8v5M12 16h.01`,
  info: `${circle(12, 12, 8.5)}M12 11v5M12 8h.01`,
  'pause-circle': `${circle(12, 12, 8.5)}M10 9v6M14 9v6`,
  'circle-dashed':
    'M10.6 3.6a8.5 8.5 0 0 1 2.8 0M17 5a8.5 8.5 0 0 1 2 2M20.4 10.6a8.5 8.5 0 0 1 0 2.8M19 17a8.5 8.5 0 0 1-2 2M13.4 20.4a8.5 8.5 0 0 1-2.8 0M7 19a8.5 8.5 0 0 1-2-2M3.6 13.4a8.5 8.5 0 0 1 0-2.8M5 7a8.5 8.5 0 0 1 2-2',
  circle: circle(12, 12, 8.5),
  'circle-dot': `${circle(12, 12, 8.5)}${circle(12, 12, 2.5)}`,
  'stop-circle': `${circle(12, 12, 8.5)}${circle(12, 12, 4)}`,
  pending: `${circle(12, 12, 8.5)}M8.5 12h.01M12 12h.01M15.5 12h.01`,
}

/** Resolve a glyph by name; unknown names fall back to a neutral circle (never a blank box). */
export function resolveIconPath(name: string | undefined): string {
  if (name && Object.prototype.hasOwnProperty.call(ICON_PATHS, name)) return ICON_PATHS[name]
  return ICON_PATHS.circle
}

export function hasIcon(name: string): boolean {
  return Object.prototype.hasOwnProperty.call(ICON_PATHS, name)
}
