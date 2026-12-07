import { type Ref, onBeforeUnmount, ref, watch } from 'vue'
import { knowledgeApi } from '../../api/knowledgeApi'

/**
 * Loads an authenticated `blob:` URL for a presentation's extracted thumbnail image asset
 * (`img-src 'self' data: blob:`). Never uses unauthenticated raw `<img src="/api/v1/...">` URLs
 * and never loads `.pptx` or `.pdf` files inline (T85 c3–c4, Invariant 14).
 */
export function usePresentationThumbnailBlob(
  entryId: Ref<string>,
  thumbnailAssetId: Ref<string | null>,
) {
  const thumbnailUrl = ref<string | null>(null)
  const loadingThumbnail = ref(false)

  let activeKey = ''
  let activeObjectUrl: string | null = null
  let cancelledSeq = 0

  function revokeCurrent() {
    cancelledSeq += 1
    activeKey = ''
    loadingThumbnail.value = false
    if (activeObjectUrl) {
      URL.revokeObjectURL(activeObjectUrl)
      activeObjectUrl = null
    }
    thumbnailUrl.value = null
  }

  watch(
    () => [entryId.value, thumbnailAssetId.value] as const,
    ([eid, aid]) => {
      if (!eid || !aid) {
        revokeCurrent()
        return
      }
      const key = `${eid}::${aid}`
      if (key === activeKey && (activeObjectUrl || loadingThumbnail.value)) {
        return
      }
      revokeCurrent()
      activeKey = key
      const seq = ++cancelledSeq
      loadingThumbnail.value = true

      void knowledgeApi
        .downloadAssetBlob(eid, aid)
        .then((blob) => {
          if (seq !== cancelledSeq) return
          const objUrl = URL.createObjectURL(blob)
          activeObjectUrl = objUrl
          thumbnailUrl.value = objUrl
        })
        .catch(() => {
          if (seq !== cancelledSeq) return
          thumbnailUrl.value = null
        })
        .finally(() => {
          if (seq === cancelledSeq) {
            loadingThumbnail.value = false
          }
        })
    },
    { immediate: true },
  )

  onBeforeUnmount(() => {
    revokeCurrent()
  })

  return {
    thumbnailUrl,
    loadingThumbnail,
  }
}
