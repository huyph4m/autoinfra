import { type Ref, onBeforeUnmount, ref, watch } from 'vue'
import { knowledgeApi } from '../../api/knowledgeApi'
import type { AssetView } from '../../model/types'

/**
 * Loads authenticated `blob:` URLs for blog cover images, image blocks, and uploaded video blocks
 * (`img-src 'self' data: blob:`, `media-src 'self' blob:`). Document blocks are NEVER loaded here
 * so documents are never rendered inline (T84 Criterion 4, Invariant 14).
 */
export function useBlogAssetBlobs(
  entryId: Ref<string>,
  assets: Ref<readonly AssetView[]>,
  wantedAssetIds: Ref<readonly string[]>,
) {
  const blobUrls = ref<Record<string, string>>({})
  const loadingIds = ref<Record<string, boolean>>({})
  const activeControllers = new Map<string, AbortController>()
  const activeEntryForAsset = new Map<string, string>()

  function revokeAsset(assetId: string) {
    activeControllers.get(assetId)?.abort()
    activeControllers.delete(assetId)
    activeEntryForAsset.delete(assetId)
    const existing = blobUrls.value[assetId]
    if (existing) {
      URL.revokeObjectURL(existing)
      const next = { ...blobUrls.value }
      delete next[assetId]
      blobUrls.value = next
    }
    if (loadingIds.value[assetId]) {
      const nextLoading = { ...loadingIds.value }
      delete nextLoading[assetId]
      loadingIds.value = nextLoading
    }
  }

  function revokeAll() {
    for (const id of Array.from(
      new Set([...Object.keys(blobUrls.value), ...activeControllers.keys()]),
    )) {
      revokeAsset(id)
    }
  }

  watch(
    () => [entryId.value, wantedAssetIds.value, assets.value] as const,
    ([eid, wantedList, assetPool]) => {
      if (!eid) {
        revokeAll()
        return
      }
      const wantedSet = new Set(wantedList.filter(Boolean))

      // Revoke any asset no longer needed or belonging to a previous entry
      for (const existingId of Object.keys(blobUrls.value)) {
        if (!wantedSet.has(existingId) || activeEntryForAsset.get(existingId) !== eid) {
          revokeAsset(existingId)
        }
      }
      for (const inflightId of activeControllers.keys()) {
        if (!wantedSet.has(inflightId) || activeEntryForAsset.get(inflightId) !== eid) {
          revokeAsset(inflightId)
        }
      }

      for (const aid of wantedSet) {
        if (blobUrls.value[aid] || activeControllers.has(aid)) continue
        const meta = assetPool.find((a) => a.id === aid)
        if (!meta) continue
        if (meta.kind !== 'image' && meta.kind !== 'video') continue

        const controller = new AbortController()
        activeControllers.set(aid, controller)
        activeEntryForAsset.set(aid, eid)
        loadingIds.value = { ...loadingIds.value, [aid]: true }

        const loadPromise =
          meta.kind === 'video'
            ? knowledgeApi.fetchRangedVideoBlob(
                eid,
                aid,
                meta.size,
                meta.media_type,
                controller.signal,
              )
            : knowledgeApi.downloadAssetBlob(eid, aid)

        void loadPromise
          .then((blob) => {
            if (controller.signal.aborted) return
            const url = URL.createObjectURL(blob)
            blobUrls.value = { ...blobUrls.value, [aid]: url }
          })
          .catch(() => {
            // Leave absent on transient or aborted fetch; reader/editor displays graceful fallback
          })
          .finally(() => {
            if (activeControllers.get(aid) === controller) {
              activeControllers.delete(aid)
              const nextLoading = { ...loadingIds.value }
              delete nextLoading[aid]
              loadingIds.value = nextLoading
            }
          })
      }
    },
    { immediate: true },
  )

  onBeforeUnmount(() => {
    revokeAll()
  })

  return {
    blobUrls,
    loadingIds,
  }
}
