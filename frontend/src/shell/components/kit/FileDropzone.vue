<script setup lang="ts">
import { ref, useId } from 'vue'
import { type DropzoneRejection, formatBytes, screenFiles } from './kitLogic'

const props = withDefaults(
  defineProps<{
    label?: string
    accept?: string
    multiple?: boolean
    maxBytes?: number
    maxFiles?: number
    /** Size/policy hook run per file before it is accepted; return a message to reject. */
    check?: (file: File) => string | null | undefined
    disabled?: boolean
  }>(),
  { label: 'Choose files or drop them here', accept: '', multiple: false, maxBytes: undefined, maxFiles: undefined, check: undefined, disabled: false },
)
const emit = defineEmits<{ files: [files: File[]]; rejected: [items: DropzoneRejection[]] }>()

const uid = useId()
const over = ref(false)
const rejected = ref<DropzoneRejection[]>([])
const picker = ref<HTMLInputElement | null>(null)

function handle(list: FileList | File[] | null | undefined) {
  const files = Array.from(list ?? [])
  const limit = props.multiple ? props.maxFiles : 1
  const res = screenFiles(files, { maxBytes: props.maxBytes, maxFiles: limit, check: props.check })
  rejected.value = res.rejected
  if (res.rejected.length) emit('rejected', res.rejected)
  if (res.accepted.length) emit('files', res.accepted)
}

function onDrop(e: DragEvent) {
  over.value = false
  if (props.disabled) return
  handle(e.dataTransfer?.files)
}

function onPick(e: Event) {
  const el = e.target as HTMLInputElement
  handle(el.files)
  el.value = ''
}
</script>

<template>
  <div class="cr-kit-drop-wrap" data-testid="file-dropzone">
    <div
      class="cr-kit-drop"
      :class="{ 'is-over': over, 'is-disabled': disabled }"
      data-testid="dropzone-area"
      @dragenter.prevent="over = !disabled"
      @dragover.prevent="over = !disabled"
      @dragleave.prevent="over = false"
      @drop.prevent="onDrop"
    >
      <p class="cr-kit-drop-text" aria-hidden="true">Drag and drop {{ multiple ? 'files' : 'a file' }} here, or</p>
      <button type="button" class="cr-btn" :disabled="disabled" :aria-describedby="`cr-drop-hint-${uid}`" @click="picker?.click()">
        {{ label }}
      </button>
      <input ref="picker" class="cr-sr-only" type="file" tabindex="-1" aria-hidden="true" :accept="accept" :multiple="multiple" :disabled="disabled" data-testid="dropzone-input" @change="onPick" />
      <p :id="`cr-drop-hint-${uid}`" class="cr-field-desc">
        <template v-if="maxBytes !== undefined">Maximum size {{ formatBytes(maxBytes) }}.</template>
      </p>
    </div>
    <ul v-if="rejected.length" class="cr-kit-drop-errors" role="alert" data-testid="dropzone-errors">
      <li v-for="(r, i) in rejected" :key="`${r.name}-${i}`" class="cr-field-error">
        {{ r.name }}: {{ r.message }} <code class="cr-kit-code">{{ r.code }}</code>
      </li>
    </ul>
  </div>
</template>
