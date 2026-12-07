import {
  type ApiClient,
  type ListResponse,
  type QueryParams,
  apiClient,
  createIdempotencyKey,
} from '../../../shell'
import type {
  ApprovedScenarioOption,
  AssetKind,
  AssetView,
  AssetsResponse,
  ConnectionOption,
  CreateDraftPayload,
  DifficultyLevel,
  DirectoryUserOption,
  EntryCountsView,
  EntryListResponse,
  EntryStatus,
  EntryView,
  KnowledgeKind,
  LaunchEntryPayload,
  LaunchEntryResponse,
  NewVersionPayload,
  PublishDraftPayload,
  PublishEntryPayload,
  SaveDraftPayload,
  SaveScriptPayload,
  ScenarioDetailView,
  ScenarioRevisionOption,
  ScriptHistoryResponse,
  ScriptView,
  SharingPayload,
  UploadView,
  UseEntryPayload,
  UsedView,
  VersionListResponse,
  VersionView,
} from '../model/types'
import {
  type KnowledgeUploadLimits,
  resolveKnowledgeLimits,
  validateUploadPrecheck,
} from '../model/uploadValidation'

export interface KnowledgeCountsFilter {
  q?: string
  category?: string
  product?: string
  tag?: string
  difficulty?: DifficultyLevel | string
  status?: EntryStatus
}

export interface KnowledgeEntriesFilter extends KnowledgeCountsFilter {
  kind?: KnowledgeKind | string
  sort?: string
  limit?: number
  offset?: number
}

export interface ChunkUploadProgress {
  phase: 'declaring' | 'uploading' | 'completing' | 'done'
  receivedBytes: number
  totalBytes: number
  percent: number
  uploadId: string | null
}

export class ClientUploadLimitError extends Error {
  override readonly name = 'ClientUploadLimitError'

  constructor(
    readonly code: string,
    message: string,
    readonly maxBytes: number,
  ) {
    super(message)
  }
}

export function createKnowledgeApi(client: ApiClient = apiClient) {
  return {
    listEntries(params: KnowledgeEntriesFilter = {}): Promise<EntryListResponse> {
      const cleanParams: QueryParams = {
        limit: params.limit ?? 100,
        offset: params.offset ?? 0,
        sort: params.sort || undefined,
        kind: params.kind || undefined,
        q: params.q?.trim() || undefined,
        category: params.category?.trim() || undefined,
        product: params.product?.trim() || undefined,
        tag: params.tag?.trim() || undefined,
        difficulty: params.difficulty || undefined,
        status: params.status || undefined,
      }
      return client.get<EntryListResponse>('/knowledge/entries', cleanParams)
    },

    getEntryCounts(params: KnowledgeCountsFilter = {}): Promise<EntryCountsView> {
      const cleanParams: QueryParams = {
        q: params.q?.trim() || undefined,
        category: params.category?.trim() || undefined,
        product: params.product?.trim() || undefined,
        tag: params.tag?.trim() || undefined,
        difficulty: params.difficulty || undefined,
        status: params.status || undefined,
      }
      return client.get<EntryCountsView>('/knowledge/entries/counts', cleanParams)
    },

    getEntry(entryId: string): Promise<EntryView> {
      return client.get<EntryView>(`/knowledge/entries/${encodeURIComponent(entryId)}`)
    },

    publishEntry(payload: PublishEntryPayload, idempotencyKey?: string): Promise<EntryView> {
      return client.post<EntryView>('/knowledge/entries', payload, {
        idempotencyKey: idempotencyKey ?? createIdempotencyKey('kc-pub'),
      })
    },

    createDraft(payload: CreateDraftPayload, idempotencyKey?: string): Promise<EntryView> {
      return client.post<EntryView>(
        '/knowledge/entries',
        {
          ...payload,
          sharing: payload.sharing ?? { audience: 'private', right: 'view', users: [] },
        },
        {
          idempotencyKey: idempotencyKey ?? createIdempotencyKey('kc-draft'),
        },
      )
    },

    saveDraft(entryId: string, payload: SaveDraftPayload): Promise<EntryView> {
      return client.put<EntryView>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/draft`,
        payload,
      )
    },

    publishDraft(
      entryId: string,
      payload: PublishDraftPayload = {},
      idempotencyKey?: string,
    ): Promise<EntryView> {
      return client.post<EntryView>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/publish`,
        payload,
        {
          idempotencyKey: idempotencyKey ?? createIdempotencyKey('kc-pubdraft'),
        },
      )
    },

    deleteDraft(entryId: string, expectedRevision?: number): Promise<void> {
      return client.delete<void>(
        `/knowledge/entries/${encodeURIComponent(entryId)}`,
        undefined,
        expectedRevision !== undefined ? { query: { expected_revision: expectedRevision } } : undefined,
      )
    },

    setRelatedEntries(entryId: string, relatedEntryIds: string[]): Promise<EntryView> {
      return client.put<EntryView>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/related`,
        { related_entry_ids: relatedEntryIds },
      )
    },

    listVersions(entryId: string): Promise<VersionListResponse> {
      return client.get<VersionListResponse>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/versions`,
      )
    },

    getVersion(entryId: string, versionNumber: number): Promise<VersionView> {
      return client.get<VersionView>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/versions/${versionNumber}`,
      )
    },

    publishNewVersion(
      entryId: string,
      payload: NewVersionPayload,
      idempotencyKey?: string,
    ): Promise<EntryView> {
      return client.post<EntryView>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/versions`,
        payload,
        {
          idempotencyKey: idempotencyKey ?? createIdempotencyKey('kc-ver'),
        },
      )
    },

    updateSharing(entryId: string, sharing: SharingPayload): Promise<EntryView> {
      return client.put<EntryView>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/sharing`,
        sharing,
      )
    },

    unpublishEntry(entryId: string): Promise<EntryView> {
      return client.post<EntryView>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/unpublish`,
        {},
      )
    },

    republishEntry(entryId: string): Promise<EntryView> {
      return client.post<EntryView>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/republish`,
        {},
      )
    },

    getScript(entryId: string): Promise<ScriptView> {
      return client.get<ScriptView>(`/knowledge/entries/${encodeURIComponent(entryId)}/script`)
    },

    listScriptVersions(entryId: string): Promise<ScriptHistoryResponse> {
      return client.get<ScriptHistoryResponse>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/script/versions`,
      )
    },

    getScriptVersion(entryId: string, versionNumber: number): Promise<ScriptView> {
      return client.get<ScriptView>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/script/versions/${versionNumber}`,
      )
    },

    saveScript(entryId: string, payload: SaveScriptPayload): Promise<ScriptView> {
      return client.put<ScriptView>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/script`,
        payload,
      )
    },

    setVideoLink(entryId: string, url: string): Promise<EntryView> {
      return client.put<EntryView>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/video`,
        { url },
      )
    },

    clearVideo(entryId: string): Promise<EntryView> {
      return client.delete<EntryView>(`/knowledge/entries/${encodeURIComponent(entryId)}/video`)
    },

    listAssets(entryId: string): Promise<AssetsResponse> {
      return client.get<AssetsResponse>(`/knowledge/entries/${encodeURIComponent(entryId)}/assets`)
    },

    downloadAssetBlob(entryId: string, assetId: string): Promise<Blob> {
      return client.get<Blob>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/assets/${encodeURIComponent(assetId)}`,
        undefined,
        { responseType: 'blob' },
      )
    },

    /**
     * Stream a video asset over authenticated HTTP `Range` requests (`X-Cyberrange-Tenant` +
     * session cookie) into a `blob:` URL (`media-src 'self' blob:`) so multi-tenant users
     * play and seek seamlessly without `422 tenant_required` on bare `<video src>` requests.
     */
    async fetchRangedVideoBlob(
      entryId: string,
      assetId: string,
      totalSize: number,
      mediaType: string,
      signal?: AbortSignal,
    ): Promise<Blob> {
      const path = `/knowledge/entries/${encodeURIComponent(entryId)}/assets/${encodeURIComponent(assetId)}`
      if (totalSize <= 0) {
        return client.get<Blob>(path, undefined, { responseType: 'blob', signal })
      }
      const rangeSize = 512 * 1024
      const parts: Blob[] = []
      let offset = 0
      while (offset < totalSize) {
        const end = Math.min(offset + rangeSize - 1, totalSize - 1)
        const part = await client.get<Blob>(path, undefined, {
          responseType: 'blob',
          headers: { Range: `bytes=${offset}-${end}` },
          signal,
        })
        parts.push(part)
        offset = end + 1
      }
      return new Blob(parts, { type: mediaType || 'video/webm' })
    },

    removeAsset(entryId: string, assetId: string): Promise<EntryView> {
      return client.delete<EntryView>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/assets/${encodeURIComponent(assetId)}`,
      )
    },

    abortUpload(uploadId: string): Promise<void> {
      return client.delete<void>(`/knowledge/uploads/${encodeURIComponent(uploadId)}`)
    },

    async uploadAssetChunked(opts: {
      entryId: string
      file: File
      kind: AssetKind
      limits?: Partial<KnowledgeUploadLimits>
      signal?: AbortSignal
      onProgress?: (progress: ChunkUploadProgress) => void
    }): Promise<AssetView> {
      const resolvedLimits = resolveKnowledgeLimits(opts.limits)
      const precheck = validateUploadPrecheck(opts.file, opts.kind, resolvedLimits)
      if (!precheck.ok) {
        throw new ClientUploadLimitError(precheck.code, precheck.message, precheck.maxBytes)
      }

      opts.onProgress?.({
        phase: 'declaring',
        receivedBytes: 0,
        totalBytes: opts.file.size,
        percent: 0,
        uploadId: null,
      })

      const declared = await client.post<UploadView>(
        `/knowledge/entries/${encodeURIComponent(opts.entryId)}/uploads`,
        {
          kind: opts.kind,
          name: opts.file.name,
          declared_type: precheck.declaredType,
          size: opts.file.size,
        },
        { signal: opts.signal },
      )

      let offset = 0
      const chunkSize = Math.max(1024, Math.min(resolvedLimits.chunkBytes, 1024 * 1024))
      try {
        while (offset < opts.file.size) {
          if (opts.signal?.aborted) {
            throw new DOMException('Upload cancelled', 'AbortError')
          }
          const nextEnd = Math.min(offset + chunkSize, opts.file.size)
          const slice = opts.file.slice(offset, nextEnd)
          const buffer = await slice.arrayBuffer()
          const updated = await client.put<UploadView>(
            `/knowledge/uploads/${encodeURIComponent(declared.id)}`,
            undefined,
            {
              query: { offset },
              rawBody: buffer,
              headers: { 'Content-Type': 'application/octet-stream' },
              signal: opts.signal,
            },
          )
          offset = updated.received
          opts.onProgress?.({
            phase: 'uploading',
            receivedBytes: offset,
            totalBytes: opts.file.size,
            percent: Math.min(99, Math.round((offset / opts.file.size) * 100)),
            uploadId: declared.id,
          })
        }

        opts.onProgress?.({
          phase: 'completing',
          receivedBytes: opts.file.size,
          totalBytes: opts.file.size,
          percent: 99,
          uploadId: declared.id,
        })

        const completed = await client.post<AssetView>(
          `/knowledge/uploads/${encodeURIComponent(declared.id)}/complete`,
          {},
          { signal: opts.signal },
        )

        opts.onProgress?.({
          phase: 'done',
          receivedBytes: opts.file.size,
          totalBytes: opts.file.size,
          percent: 100,
          uploadId: declared.id,
        })

        return completed
      } catch (err) {
        if (opts.signal?.aborted) {
          await client
            .delete<void>(`/knowledge/uploads/${encodeURIComponent(declared.id)}`)
            .catch(() => undefined)
        }
        throw err
      }
    },

    useEntry(
      entryId: string,
      payload: UseEntryPayload = {},
      idempotencyKey?: string,
    ): Promise<UsedView> {
      return client.post<UsedView>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/use`,
        payload,
        {
          idempotencyKey: idempotencyKey ?? createIdempotencyKey('kc-use'),
        },
      )
    },

    launchEntry(
      entryId: string,
      payload: LaunchEntryPayload,
      idempotencyKey?: string,
    ): Promise<LaunchEntryResponse> {
      return client.post<LaunchEntryResponse>(
        `/knowledge/entries/${encodeURIComponent(entryId)}/launch`,
        payload,
        {
          idempotencyKey: idempotencyKey ?? createIdempotencyKey('kc-launch'),
        },
      )
    },

    listApprovedScenarios(): Promise<ListResponse<ApprovedScenarioOption>> {
      return client.list<ApprovedScenarioOption>('/scenarios', {
        status: 'approved',
        limit: 100,
        sort: 'title',
      })
    },

    getScenarioDetail(scenarioId: string): Promise<ScenarioDetailView> {
      return client.get<ScenarioDetailView>(`/scenarios/${encodeURIComponent(scenarioId)}`)
    },

    listScenarioRevisions(scenarioId: string): Promise<ListResponse<ScenarioRevisionOption>> {
      return client.list<ScenarioRevisionOption>(
        `/scenarios/${encodeURIComponent(scenarioId)}/revisions`,
        { limit: 100 },
      )
    },

    getRevisionDetail(revisionId: string): Promise<ScenarioRevisionOption> {
      return client.get<ScenarioRevisionOption>(`/revisions/${encodeURIComponent(revisionId)}`)
    },

    listConnections(): Promise<ListResponse<ConnectionOption>> {
      return client.list<ConnectionOption>('/connections', { limit: 100 })
    },

    listUsers(): Promise<ListResponse<DirectoryUserOption>> {
      return client.list<DirectoryUserOption>('/users', { limit: 100 })
    },
  }
}

export const knowledgeApi = createKnowledgeApi(apiClient)
