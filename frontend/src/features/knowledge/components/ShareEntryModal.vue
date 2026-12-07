<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  ErrorBanner,
  FormField,
  ModalDialog,
  TagInput,
  useAuth,
  useToasts,
} from '../../../shell'
import { knowledgeApi } from '../api/knowledgeApi'
import { getKnowledgeKindModule } from '../kinds/registry'
import { type FieldErrorMap, extractFieldErrorsFromApiError } from '../model/fieldErrors'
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

const audience = ref<EntryAudience>('private')
const right = ref<EntryRight>('view')
const sharedUsers = ref<string[]>([])
const directoryUsers = ref<DirectoryUserOption[]>([])
const saving = ref(false)
const fieldErrors = ref<FieldErrorMap>({})

const kindMod = computed(() => getKnowledgeKindModule(props.entry.kind))
const canManagePlatform = computed(() => auth.hasPermission('knowledge.manage'))
const canReadUsers = computed(() => auth.hasPermission('user.manage'))
const supportsUseRight = computed(() => kindMod.value.supportedRights.includes('use'))
const directorySuggestions = computed(() => directoryUsers.value.map((u) => u.id))

watch(
  () => props.open,
  async (isOpen) => {
    if (!isOpen) return
    fieldErrors.value = {}
    audience.value = props.entry.sharing.audience
    right.value = props.entry.sharing.right
    sharedUsers.value = [...props.entry.sharing.users]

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
    right.value = supportsUseRight.value ? 'use' : 'view'
  }
})

function toggleDirectoryUser(userId: string) {
  const set = new Set(sharedUsers.value)
  if (set.has(userId)) set.delete(userId)
  else set.add(userId)
  sharedUsers.value = Array.from(set)
}

async function onSubmit() {
  fieldErrors.value = {}

  const normalized = normalizeSharingPayload(
    audience.value,
    right.value,
    sharedUsers.value,
    kindMod.value.supportedRights,
  )
  if (!normalized.ok) {
    fieldErrors.value = {
      [normalized.field]: { code: normalized.code, message: normalized.error },
    }
    return
  }

  saving.value = true
  try {
    const updated = await knowledgeApi.updateSharing(props.entry.id, normalized.payload)
    toasts.success(`Sharing updated to "${updated.sharing.audience}" (${updated.sharing.right}).`)
    emit('updated', updated)
  } catch (err) {
    fieldErrors.value = extractFieldErrorsFromApiError(err)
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
      <div v-if="fieldErrors.general" style="margin-bottom: 14px">
        <ErrorBanner
          :error="{ code: fieldErrors.general.code, message: fieldErrors.general.message }"
          dismissible
          @dismiss="delete fieldErrors.general"
        />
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

      <FormField
        v-slot="{ id, describedby, invalid }"
        label="Audience"
        help="Changes take effect immediately on every list, search, detail, and asset download request."
        :error="fieldErrors.audience?.message"
        :code="fieldErrors.audience?.code"
      >
        <select
          :id="id"
          v-model="audience"
          class="cr-select"
          :class="{ invalid }"
          :aria-describedby="describedby"
          data-testid="share-audience-select"
        >
          <option value="private">Private (owner &amp; tenant curators only)</option>
          <option value="users">Named users (selected user IDs in this tenant)</option>
          <option value="tenant">Tenant ({{ props.entry.tenant }})</option>
          <option
            value="platform"
            :disabled="!canManagePlatform && props.entry.sharing.audience !== 'platform'"
          >
            Platform (all tenants{{ canManagePlatform ? '' : ' — requires knowledge.manage' }})
          </option>
        </select>
      </FormField>

      <FormField
        v-slot="{ id, describedby, invalid }"
        label="Granted Right"
        help="Platform audience never grants edit."
        :error="fieldErrors.right?.message"
        :code="fieldErrors.right?.code"
      >
        <select
          :id="id"
          v-model="right"
          class="cr-select"
          :class="{ invalid }"
          :aria-describedby="describedby"
          :disabled="audience === 'private'"
          data-testid="share-right-select"
        >
          <option value="view">View — read content &amp; download assets</option>
          <option v-if="supportsUseRight" value="use">
            Use — view + copy scenario &amp; launch instances
          </option>
          <option v-if="audience !== 'platform'" value="edit">
            Edit — publish new versions &amp; manage content
          </option>
        </select>
      </FormField>

      <div v-if="audience === 'users'">
        <FormField
          v-slot="{ id }"
          label="Named User IDs"
          required
          help="Type a user ID (e.g. usr_000002) and press Enter or comma."
          :error="fieldErrors.users?.message"
          :code="fieldErrors.users?.code"
        >
          <div style="width: 100%" data-testid="share-users-field">
            <TagInput
              :input-id="id"
              :model-value="sharedUsers"
              :suggestions="directorySuggestions"
              label="Named User IDs"
              :max="100"
              placeholder="usr_000002"
              @update:model-value="(next) => (sharedUsers = next)"
            />
          </div>
        </FormField>

        <div
          v-if="directoryUsers.length > 0"
          class="kc-chip-row"
          style="margin-top: 4px"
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
