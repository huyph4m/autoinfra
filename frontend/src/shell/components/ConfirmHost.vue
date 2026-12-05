<script setup lang="ts">
import { useConfirm } from '../composables/confirm'
import ConfirmDialog from './ConfirmDialog.vue'

const { activeConfirm, settle } = useConfirm()
</script>

<template>
  <ConfirmDialog
    :open="Boolean(activeConfirm)"
    :title="activeConfirm?.title ?? ''"
    :message="activeConfirm?.message ?? ''"
    :confirm-label="activeConfirm?.confirmLabel"
    :cancel-label="activeConfirm?.cancelLabel"
    :tone="activeConfirm?.tone ?? 'danger'"
    :require-text="activeConfirm?.requireText"
    :require-reason="activeConfirm?.requireReason"
    :reason-label="activeConfirm?.reasonLabel"
    :reason-placeholder="activeConfirm?.reasonPlaceholder"
    @confirm="(p) => settle(true, p.reason)"
    @cancel="settle(false)"
  />
</template>
