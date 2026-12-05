<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { ApiError, ErrorBanner, ModalDialog, useAuth, useToasts } from '../../../shell'
import { knowledgeApi } from '../api/knowledgeApi'
import type { DirectoryUserOption, EntryAudience, EntryRight, EntryView } from '../model/types'
import { normalizeSharingPayload } from '../model/uploadValidation'

const props = defineProps<{
  open: boolean
  entry: EntryView
}>()

const emit = defineEmits<{
  close: []
  updated: [entry: EntryView]
}>()

const auth = useAuth()
const toasts = useToasts()
const baseId = useId()

const audience = ref<EntryAudience>('private')
const right = ref<EntryRight>('view')
const usersInput = ref('')
const directoryUsers = ref<DirectoryUserOption[]>([])
const saving = ref(false)
const apiError = ref<ApiError | { code?: string; message?: string } | null>(null)
const validationError = ref('')

const canManagePlatform = computed(() => auth.hasPermission('knowledge.manage'))
const canReadUsers = computed(() => auth.hasPermission('user.manage'))

watch(
  () => props.open,
  async (isOpen) => {
    if (!isOpen) return
    apiError.value = null
    validationError.value = ''
    audience.value = props.entry.sharing.audience
    right.value = props.entry.sharing.right
    usersInput.value = props.entry.sharing.users.join(', ')

    if (canReadUsers.value) {
      try {
        const res = await knowledgeApi.listUsers()
        directoryUsers.value = res.items
      } catch {
        directoryUsers.value = []
      }
    }
  },
  { immediate: true },
)

watch(audience, (nextAud) => {
  if (nextAud === 'private') {
    right.value = 'view'
  } else if (nextAud === 'platform' && right.value === 'edit') {
    right.value = 'use'
  }
})

function toggleDirectoryUser(userId: string) {
  const tokens = usersInput.value
    .split(',')
    .map((u) => u.trim())
    .filter(Boolean)
  const set = new Set(tokens)
  if (set.has(userId)) set.delete(userId)
  else set.add(userId)
  usersInput.value = Array.from(set).join(', ')
}

async function onSubmit() {
  apiError.value = null
  validationError.value = ''

  const tokens = usersInput.value
    .split(',')
    .map((u) => u.trim())
    .filter(Boolean)
  const normalized = normalizeSharingPayload(audience.value, right.value, tokens)
  if (!normalized.ok) {
    validationError.value = normalized.error
    return
  }

  saving.value = true
  try {
    const updated = await knowledgeApi.updateSharing(props.entry.id, normalized.payload)
    toasts.success(`Sharing updated to "${updated.sharing.audience}" (${updated.sharing.right}).`)
    emit('updated', updated)
  } catch (err) {
    apiError.value =
      err instanceof ApiError
        ? err
        : { code: 'sharing_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <ModalDialog
    :open="props.open"
    title="Share Knowledge Center Entry"
    test-id="share-entry-modal"
    @close="emit('close')"
  >
    <form id="kc-share-form" @submit.prevent="onSubmit">
      <div v-if="apiError" style="margin-bottom: 14px">
        <ErrorBanner :error="apiError" dismissible @dismiss="apiError = null" />
      </div>
      <div
        v-if="validationError"
        class="cr-banner cr-banner-danger"
        role="alert"
        style="margin-bottom: 14px"
        data-testid="share-validation-error"
      >
        <span>{{ validationError }}</span>
      </div>

      <div class="cr-banner cr-banner-info" style="margin-bottom: 14px" data-testid="share-current-summary">
        <div>
          <strong>Current sharing:</strong>
          {{ props.entry.sharing.audience }} ({{ props.entry.sharing.right }})
          <span v-if="props.entry.sharing.users.length > 0">
            — {{ props.entry.sharing.users.join(', ') }}
          </span>
        </div>
      </div>

      <div class="cr-field">
        <label class="cr-field-label" :for="`${baseId}-audience`">Audience</label>
        <select
          :id="`${baseId}-audience`"
          v-model="audience"
          class="cr-select"
          data-testid="share-audience-select"
        >
          <option value="private">Private (owner &amp; tenant curators only)</option>
          <option value="users">Named users (selected user IDs in this tenant)</option>
          <option value="tenant">Tenant ({{ props.entry.tenant }})</option>
          <option value="platform" :disabled="!canManagePlatform && props.entry.sharing.audience !== 'platform'">
            Platform (all tenants{{ canManagePlatform ? '' : ' — requires knowledge.manage' }})
          </option>
        </select>
        <p class="cr-field-desc">
          Changes take effect immediately on every list, search, detail, and asset download request.
        </p>
      </div>

      <div class="cr-field">
        <label class="cr-field-label" :for="`${baseId}-right`">Granted Right</label>
        <select
          :id="`${baseId}-right`"
          v-model="right"
          class="cr-select"
          :disabled="audience === 'private'"
          data-testid="share-right-select"
        >
          <option value="view">View — read overview, script, video &amp; download assets</option>
          <option value="use">Use — view + copy scenario &amp; launch instances</option>
          <option v-if="audience !== 'platform'" value="edit">
            Edit — use + publish new versions, edit script &amp; manage assets
          </option>
        </select>
      </div>

      <div v-if="audience === 'users'" class="cr-field" style="margin-bottom: 0">
        <label class="cr-field-label" :for="`${baseId}-users`">
          Named User IDs (comma-separated)
          <span class="cr-required-star" aria-hidden="true">*</span>
        </label>
        <input
          :id="`${baseId}-users`"
          v-model="usersInput"
          type="text"
          class="cr-input"
          placeholder="usr_000002, usr_000003"
          data-testid="share-users-input"
        />
        <div
          v-if="directoryUsers.length > 0"
          class="kc-chip-row"
          style="margin-top: 8px"
          data-testid="share-directory-suggestions"
        >
          <button
            v-for="u in directoryUsers"
            :key="u.id"
            type="button"
            class="cr-btn cr-btn-sm"
            :data-testid="`share-pick-user-${u.login}`"
            @click="toggleDirectoryUser(u.id)"
          >
            {{ u.display_name }} ({{ u.login }} · {{ u.id }})
          </button>
        </div>
      </div>
    </form>

    <template #footer>
      <button
        type="button"
        class="cr-btn"
        :disabled="saving"
        data-testid="share-cancel-btn"
        @click="emit('close')"
      >
        Cancel
      </button>
      <button
        type="submit"
        form="kc-share-form"
        class="cr-btn cr-btn-primary"
        :disabled="saving"
        data-testid="share-save-btn"
      >
        {{ saving ? 'Saving…' : 'Save Sharing' }}
      </button>
    </template>
  </ModalDialog>
</template>
