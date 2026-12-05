<script setup lang="ts">
import { reactive } from 'vue'
import { currentIdentity, setIdentity } from '../api/client'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
const form = reactive({
  principal: currentIdentity()?.principal ?? '',
  tenant: currentIdentity()?.tenant ?? '',
  roles: currentIdentity()?.roles ?? 'template_owner',
  projects: currentIdentity()?.projects ?? '',
})
async function apply() {
  setIdentity({ ...form })
  d.needsIdentity = false
  d.closeDialog()
  await d.loadCatalog()
}
</script>

<template>
  <div class="modal-backdrop" @click.self="d.closeDialog()">
    <form class="modal" role="dialog" aria-label="Identity" data-testid="identity-dialog" @submit.prevent="apply">
      <header>
        <h2>Identity</h2>
        <button type="button" class="icon-btn" aria-label="Close" @click="d.closeDialog()"><Icon name="close" /></button>
      </header>
      <p class="warn">
        This build uses the non-production header identity. Anyone who can reach the server can claim any identity; a
        production deployment authenticates through its identity provider instead.
      </p>
      <label>Principal<input v-model="form.principal" required /></label>
      <label>Tenant<input v-model="form.tenant" required /></label>
      <label>Roles (comma separated)<input v-model="form.roles" required /></label>
      <label>Projects (comma separated)<input v-model="form.projects" /></label>
      <button class="btn primary" type="submit">Use this identity</button>
    </form>
  </div>
</template>
