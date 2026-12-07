<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ApiError, ErrorBanner, ShellIcon, StatusBadge } from '../../../shell'
import { fetchSettingsStatus } from '../api'
import SettingsBreadcrumb from '../components/SettingsBreadcrumb.vue'
import SettingsRestartBanner from '../components/SettingsRestartBanner.vue'
import type { SettingsStatusView } from '../types'

interface FileTypeSpec {
  category: string
  formats: string
  mimeTypes: string[]
  usedIn: string
  verification: string
}

const FILE_TYPE_SPECS: readonly FileTypeSpec[] = [
  {
    category: 'Demo & block videos',
    formats: '.mp4, .webm, .ogg',
    mimeTypes: ['video/mp4', 'video/webm', 'video/ogg'],
    usedIn: 'Scenario demo videos, Blog video blocks, Video demos',
    verification: 'Sniffed from container magic bytes (ftyp, EBML/webm, OggS); range-streamed.',
  },
  {
    category: 'Images & posters',
    formats: '.png, .jpg/.jpeg, .gif',
    mimeTypes: ['image/png', 'image/jpeg', 'image/gif'],
    usedIn: 'Scenario attachments, Blog covers & image blocks, Video demo posters',
    verification: 'Sniffed from PNG/JPEG/GIF byte headers; SVG is refused to prevent active script content.',
  },
  {
    category: 'Documents',
    formats: '.pdf, .docx, .pptx, .txt/.md/.csv',
    mimeTypes: [
      'application/pdf',
      'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
      'application/vnd.openxmlformats-officedocument.presentationml.presentation',
      'text/plain',
    ],
    usedIn: 'Blog document blocks and scenario attachments (PDF/text)',
    verification:
      'PDF header or OOXML container inspection (entry count, ratio, macro-free, no OLE/ActiveX/XXE); served as download attachment with nosniff.',
  },
  {
    category: 'Presentations',
    formats: '.pptx (+ optional .pdf rendition)',
    mimeTypes: [
      'application/vnd.openxmlformats-officedocument.presentationml.presentation',
      'application/pdf',
    ],
    usedIn: 'Presentation (PPTX) entries',
    verification:
      'Validated macro-free OOXML package without disk extraction or server-side rendering; slide outline text is screened.',
  },
]

const status = ref<SettingsStatusView | null>(null)
const loadError = ref<ApiError | Error | null>(null)

async function loadStatus() {
  loadError.value = null
  try {
    status.value = await fetchSettingsStatus()
  } catch (err) {
    loadError.value = err instanceof Error ? err : new Error('Failed to load settings status.')
  }
}

onMounted(() => {
  void loadStatus()
})
</script>

<template>
  <div class="cr-allowed-types" data-testid="allowed-file-types-view">
    <SettingsBreadcrumb section="KNOWLEDGE CENTER" current="Allowed file types" />

    <div class="cr-page-header">
      <div>
        <h1>Allowed file types</h1>
        <p>
          Closed upload allow-list enforced by byte-content sniffing and container inspection across
          all four Knowledge Center asset kinds (safety invariant 14).
        </p>
      </div>
      <router-link to="/settings/knowledge-storage-limits" class="cr-btn cr-btn-sm">
        <span>Storage &amp; size limits</span>
        <ShellIcon name="chevron-right" :size="14" />
      </router-link>
    </div>

    <SettingsRestartBanner :pending-restarts="status?.pending_restarts ?? []" />

    <ErrorBanner v-if="loadError" :error="loadError" retryable @retry="loadStatus" />

    <section class="cr-card" aria-labelledby="cr-allowlist-heading">
      <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 12px">
        <h2 id="cr-allowlist-heading" style="margin: 0; font-size: 16px">
          Content-verified upload allow-list (read-only)
        </h2>
        <StatusBadge status="enforced" tone="success" label="Fail-closed allow-list" :dot="true" />
      </div>

      <p class="cr-field-desc" style="margin-bottom: 14px">
        File types are decided from file bytes rather than file names, and the declared
        <code>Content-Type</code> must agree with the sniffed media type. HTML, SVG, scripts,
        macros, embedded OLE/ActiveX objects, encrypted archives, and unknown formats are refused
        before storage. External video links are stored as metadata only and never fetched by the
        server.
      </p>

      <div class="cr-table-scroll">
        <table class="cr-table" data-testid="allowed-file-types-table">
          <caption>Knowledge Center allowed upload file types</caption>
          <thead>
            <tr>
              <th scope="col">Asset category</th>
              <th scope="col">Extensions</th>
              <th scope="col">Verified MIME types</th>
              <th scope="col">Used in</th>
              <th scope="col">Inspection rule</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in FILE_TYPE_SPECS" :key="row.category">
              <td style="font-weight: 600">{{ row.category }}</td>
              <td><code style="font-family: var(--cr-mono); font-size: 12px">{{ row.formats }}</code></td>
              <td>
                <div style="display: flex; flex-direction: column; gap: 3px">
                  <code
                    v-for="mime in row.mimeTypes"
                    :key="mime"
                    style="font-family: var(--cr-mono); font-size: 11.5px"
                  >
                    {{ mime }}
                  </code>
                </div>
              </td>
              <td>{{ row.usedIn }}</td>
              <td style="font-size: 12.5px; color: var(--cr-ink-secondary)">
                {{ row.verification }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>
</template>
