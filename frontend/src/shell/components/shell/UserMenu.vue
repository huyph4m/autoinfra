<script setup lang="ts">
import { computed, ref } from 'vue'
import { useAuth } from '../../auth/store'
import { useTheme } from '../../composables/theme'
import { t } from '../../i18n/strings'
import Icon from '../Icon.vue'
import Popover from '../Popover.vue'

// User menu & preferences (S-09): account, theme (light/dark/system), density, password, sign out.
const props = defineProps<{ signingOut: boolean }>()
const emit = defineEmits<{ 'change-password': []; 'sign-out': [] }>()

const auth = useAuth()
const { theme, preference, density, setTheme, setDensity, toggleTheme } = useTheme()
const open = ref(false)

const displayName = computed(() => auth.state.user?.display_name || auth.state.user?.login || 'Account')
const initials = computed(() => {
  const words = displayName.value.trim().split(/\s+/).filter(Boolean)
  const letters = words.length > 1 ? `${words[0][0]}${words[words.length - 1][0]}` : displayName.value.slice(0, 2)
  return letters.toUpperCase()
})
const roles = computed(() =>
  auth.activeRoles.value.filter((r) => !(auth.isPlatformAdmin.value && r === 'platform_admin')),
)

function run(close: (restore?: boolean) => void, action: () => void) {
  close(true)
  action()
}
</script>

<template>
  <div class="cr-user-menu" data-testid="shell-user-chip">
    <Popover v-model:open="open" menu role="dialog" label="Account" test-id="shell-user-panel">
      <template #trigger="{ toggle, open: isOpen, panelId }">
        <button
          type="button"
          class="cr-topbar-btn cr-user-trigger"
          :aria-expanded="isOpen"
          :aria-controls="isOpen ? panelId : undefined"
          aria-haspopup="dialog"
          data-testid="shell-user-menu"
          @click="toggle"
        >
          <span class="cr-avatar" aria-hidden="true">{{ initials }}</span>
          <span class="cr-sr-only">Account menu for {{ displayName }}</span>
        </button>
      </template>
      <template #default="{ close }">
        <div class="cr-user-head">
          <span class="cr-avatar is-lg" aria-hidden="true">{{ initials }}</span>
          <div class="cr-menu-row-body">
            <span class="cr-menu-row-title">{{ displayName }}</span>
            <span class="cr-menu-row-sub">
              {{ auth.state.user?.login }}<template v-if="auth.state.activeTenant"> · {{ auth.state.activeTenant }}</template>
            </span>
          </div>
        </div>
        <div v-if="auth.isPlatformAdmin.value || roles.length" class="cr-user-roles">
          <span v-if="auth.isPlatformAdmin.value" class="cr-status-badge cr-tone-info" data-testid="shell-platform-admin">Platform admin</span>
          <span v-for="role in roles" :key="role" class="cr-status-badge cr-tone-neutral">{{ role.replace(/_/g, ' ') }}</span>
        </div>
        <div class="cr-popover-sep" role="separator" />
        <div role="menu" aria-label="Preferences and account">
          <button
            type="button"
            role="menuitem"
            class="cr-menu-item"
            data-testid="theme-toggle"
            @click="run(close, toggleTheme)"
          >
            <Icon :name="theme === 'light' ? 'moon' : 'sun'" :size="16" />
            <span>{{ theme === 'light' ? 'Switch to dark theme' : 'Switch to light theme' }}</span>
          </button>
          <button
            type="button"
            role="menuitemcheckbox"
            class="cr-menu-item"
            :aria-checked="preference === 'system'"
            data-testid="theme-system"
            @click="setTheme(preference === 'system' ? theme : 'system')"
          >
            <Icon name="monitor" :size="16" />
            <span>Follow system theme</span>
            <Icon v-if="preference === 'system'" class="cr-menu-item-meta" name="check" :size="16" />
          </button>
          <button
            type="button"
            role="menuitemcheckbox"
            class="cr-menu-item"
            :aria-checked="density === 'compact'"
            data-testid="density-toggle"
            @click="setDensity(density === 'compact' ? 'balanced' : 'compact')"
          >
            <Icon name="density" :size="16" />
            <span>Compact density</span>
            <Icon v-if="density === 'compact'" class="cr-menu-item-meta" name="check" :size="16" />
          </button>
          <div class="cr-popover-sep" role="separator" />
          <button
            type="button"
            role="menuitem"
            class="cr-menu-item"
            data-testid="open-change-password"
            @click="run(close, () => emit('change-password'))"
          >
            <Icon name="key" :size="16" />
            <span>Change password</span>
          </button>
          <button
            type="button"
            role="menuitem"
            class="cr-menu-item"
            :disabled="props.signingOut"
            data-testid="shell-sign-out"
            @click="run(close, () => emit('sign-out'))"
          >
            <Icon name="logout" :size="16" />
            <span>{{ props.signingOut ? t('topbar.signingOut') : t('topbar.signOut') }}</span>
          </button>
        </div>
      </template>
    </Popover>
  </div>
</template>

<style>
.cr-user-menu {
  display: inline-flex;
}
.cr-user-trigger {
  padding: 0 2px;
}
.cr-user-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px;
}
.cr-avatar.is-lg {
  width: 36px;
  height: 36px;
  font-size: var(--cr-fs-sm);
}
.cr-user-roles {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  padding: 0 10px 8px;
}
</style>
