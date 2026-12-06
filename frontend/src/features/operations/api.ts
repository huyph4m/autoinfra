import {
  type ApiClient,
  type ListResponse,
  apiClient,
  createIdempotencyKey,
} from '../../shell'
import type {
  BakeOffCreatePayload,
  BakeOffReportView,
  BakeOffView,
  BaselineReadingInput,
  CharterCreatePayload,
  CharterListQuery,
  CharterListResponse,
  CharterView,
  CloseoutView,
  EmergencyDisconnectView,
  EnforcementRequestView,
  EvidenceRecoverView,
  EvidenceView,
  GateStageValue,
  GateView,
  JobStatusView,
  ObservationsInput,
  PocSessionView,
  QuarantineLiftView,
  QuarantineState,
  RangeListResponse,
  ReservationListResponse,
  ResolutionView,
  ResolveTestCasePayload,
  RunApprovePayload,
  RunCreatePayload,
  RunListQuery,
  RunListResponse,
  RunView,
  ScenarioSummaryRef,
  ScorecardView,
  TestCaseDetailView,
  TestCaseListQuery,
  TestCaseListResponse,
  TimelineView,
  VendorGrantListResponse,
  VendorGrantView,
  VendorMemberListResponse,
  VendorMemberView,
} from './types'

export function createOperationsApi(client: ApiClient = apiClient) {
  return {
    // ---- Shared Infrastructure Lookups ----
    listReservations(
      params: { state?: string; limit?: number; offset?: number } = { limit: 100 },
    ): Promise<ReservationListResponse> {
      return client.list('/reservations', params)
    },

    listRanges(
      params: { state?: string; limit?: number; offset?: number } = { limit: 100 },
    ): Promise<RangeListResponse> {
      return client.list('/ranges', params)
    },

    resetRange(
      rangeId: string,
      idempotencyKey = createIdempotencyKey('rng-reset'),
    ): Promise<JobStatusView> {
      return client.post(`/ranges/${encodeURIComponent(rangeId)}/reset`, undefined, {
        idempotencyKey,
      })
    },

    listApprovedScenarios(limit = 100): Promise<ListResponse<ScenarioSummaryRef>> {
      return client.list('/scenarios', { status: 'approved', limit })
    },

    getScenario(scenarioId: string): Promise<ScenarioSummaryRef> {
      return client.get(`/scenarios/${encodeURIComponent(scenarioId)}`)
    },

    getJob(jobId: string): Promise<JobStatusView> {
      return client.get(`/jobs/${encodeURIComponent(jobId)}`)
    },

    // ---- Test Cases & Stimulus Resolver ----
    listTestCases(params: TestCaseListQuery = {}): Promise<TestCaseListResponse> {
      return client.list('/testcases', params)
    },

    getTestCase(testCaseId: string, version?: number): Promise<TestCaseDetailView> {
      return client.get(`/testcases/${encodeURIComponent(testCaseId)}`, {
        version,
      })
    },

    resolveTestCase(
      testCaseId: string,
      body: ResolveTestCasePayload,
      idempotencyKey = createIdempotencyKey('tc-resolve'),
    ): Promise<ResolutionView> {
      const payload: Record<string, unknown> = {
        reservation_id: body.reservation_id,
        enforcement_mode: body.enforcement_mode ?? 'observation',
      }
      if (body.version !== undefined && body.version !== null) {
        payload.version = body.version
      }
      if (body.variant_id) {
        payload.variant_id = body.variant_id
      }
      return client.post(`/testcases/${encodeURIComponent(testCaseId)}/resolve`, payload, {
        idempotencyKey,
      })
    },

    // ---- Evaluation Runs & Emergency Controls ----
    listRuns(params: RunListQuery = {}): Promise<RunListResponse> {
      return client.list('/runs', params)
    },

    getRun(runId: string): Promise<RunView> {
      return client.get(`/runs/${encodeURIComponent(runId)}`)
    },

    createRun(
      body: RunCreatePayload,
      idempotencyKey = createIdempotencyKey('run-create'),
    ): Promise<RunView> {
      const payload: Record<string, unknown> = {
        stimulus_plan_id: body.stimulus_plan_id,
        range_id: body.range_id,
        seed: body.seed ?? 0,
      }
      if (body.starts_at) {
        payload.starts_at = body.starts_at
      }
      return client.post('/runs', payload, { idempotencyKey })
    },

    approveRun(
      runId: string,
      body: RunApprovePayload,
      idempotencyKey = createIdempotencyKey('run-approve'),
    ): Promise<RunView> {
      return client.post(`/runs/${encodeURIComponent(runId)}/approve`, body, { idempotencyKey })
    },

    startRun(
      runId: string,
      idempotencyKey = createIdempotencyKey('run-start'),
    ): Promise<JobStatusView> {
      return client.post(`/runs/${encodeURIComponent(runId)}/start`, undefined, { idempotencyKey })
    },

    emergencyStopRun(
      runId: string,
      reason: string,
      idempotencyKey = createIdempotencyKey('run-estop'),
    ): Promise<RunView> {
      return client.post(
        `/runs/${encodeURIComponent(runId)}/stop`,
        { reason },
        { idempotencyKey },
      )
    },

    getRunTimeline(runId: string): Promise<TimelineView> {
      return client.get(`/runs/${encodeURIComponent(runId)}/timeline`)
    },

    recoverEvidence(
      runId: string,
      reason: string,
      idempotencyKey = createIdempotencyKey('ev-recover'),
    ): Promise<EvidenceRecoverView> {
      return client.post(
        `/runs/${encodeURIComponent(runId)}/evidence/recover`,
        { reason },
        { idempotencyKey },
      )
    },

    // ---- Emergency Access Disconnect & Quarantine ----
    getQuarantineState(reservationId: string): Promise<QuarantineState> {
      return client.get(`/reservations/${encodeURIComponent(reservationId)}/quarantine`)
    },

    emergencyDisconnect(
      reservationId: string,
      reason: string,
      quarantine = true,
      idempotencyKey = createIdempotencyKey('res-edisconnect'),
    ): Promise<EmergencyDisconnectView> {
      return client.post(
        `/reservations/${encodeURIComponent(reservationId)}/emergency-disconnect`,
        { reason, quarantine },
        { idempotencyKey },
      )
    },

    liftQuarantine(
      reservationId: string,
      reason: string,
      idempotencyKey = createIdempotencyKey('res-qlift'),
    ): Promise<QuarantineLiftView> {
      return client.post(
        `/reservations/${encodeURIComponent(reservationId)}/quarantine/lift`,
        { reason },
        { idempotencyKey },
      )
    },

    // ---- Evidence Packages & Scorecards ----
    getEvidence(runId: string): Promise<EvidenceView> {
      return client.get(`/runs/${encodeURIComponent(runId)}/evidence`)
    },

    getScorecard(runId: string): Promise<ScorecardView> {
      return client.get(`/runs/${encodeURIComponent(runId)}/scorecard`)
    },

    exportEvidenceZip(runId: string): Promise<Blob> {
      return client.get(`/runs/${encodeURIComponent(runId)}/evidence/export`, undefined, {
        responseType: 'blob',
      })
    },

    // ---- POC Charters ----
    listCharters(params: CharterListQuery = {}): Promise<CharterListResponse> {
      return client.list('/poc/charters', params)
    },

    getCharter(charterId: string): Promise<CharterView> {
      return client.get(`/poc/charters/${encodeURIComponent(charterId)}`)
    },

    createCharter(
      body: CharterCreatePayload,
      idempotencyKey = createIdempotencyKey('poc-charter'),
    ): Promise<CharterView> {
      const payload: Record<string, unknown> = { charter: body.charter }
      if (body.topology_revision_id) {
        payload.topology_revision_id = body.topology_revision_id
      }
      return client.post('/poc/charters', payload, { idempotencyKey })
    },

    submitCharter(
      charterId: string,
      idempotencyKey = createIdempotencyKey('poc-submit'),
    ): Promise<CharterView> {
      return client.post(`/poc/charters/${encodeURIComponent(charterId)}/submit`, undefined, {
        idempotencyKey,
      })
    },

    approveCharter(
      charterId: string,
      role: string,
      idempotencyKey = createIdempotencyKey('poc-approve'),
    ): Promise<CharterView> {
      return client.post(
        `/poc/charters/${encodeURIComponent(charterId)}/approve`,
        { role },
        { idempotencyKey },
      )
    },

    rejectCharter(
      charterId: string,
      role: string,
      reason: string,
      idempotencyKey = createIdempotencyKey('poc-reject'),
    ): Promise<CharterView> {
      return client.post(
        `/poc/charters/${encodeURIComponent(charterId)}/reject`,
        { role, reason },
        { idempotencyKey },
      )
    },

    revokeCharter(
      charterId: string,
      reason: string,
      idempotencyKey = createIdempotencyKey('poc-revoke'),
    ): Promise<CharterView> {
      return client.post(
        `/poc/charters/${encodeURIComponent(charterId)}/revoke`,
        { reason },
        { idempotencyKey },
      )
    },

    // ---- POC Sessions & Stage Gates ----
    provisionPocSession(
      reservationId: string,
      charterId: string,
      idempotencyKey = createIdempotencyKey('poc-provision'),
    ): Promise<JobStatusView> {
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/provision`,
        { charter_id: charterId },
        { idempotencyKey },
      )
    },

    getPocSession(reservationId: string): Promise<PocSessionView> {
      return client.get(`/poc/reservations/${encodeURIComponent(reservationId)}/session`)
    },

    getPocGate(reservationId: string, stage: GateStageValue): Promise<GateView> {
      return client.get(`/poc/reservations/${encodeURIComponent(reservationId)}/gate`, { stage })
    },

    recordBaseline(
      reservationId: string,
      readings: BaselineReadingInput[],
      idempotencyKey = createIdempotencyKey('poc-baseline'),
    ): Promise<PocSessionView> {
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/baseline`,
        { readings },
        { idempotencyKey },
      )
    },

    revokeBaseline(
      reservationId: string,
      reason: string,
      idempotencyKey = createIdempotencyKey('poc-base-rev'),
    ): Promise<PocSessionView> {
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/baseline/revoke`,
        { reason },
        { idempotencyKey },
      )
    },

    recordObservations(
      reservationId: string,
      body: ObservationsInput,
      idempotencyKey = createIdempotencyKey('poc-obs'),
    ): Promise<PocSessionView> {
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/observations`,
        body,
        { idempotencyKey },
      )
    },

    requestEnforcement(
      reservationId: string,
      idempotencyKey = createIdempotencyKey('poc-enf-req'),
    ): Promise<EnforcementRequestView> {
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/enforcement/request`,
        undefined,
        { idempotencyKey },
      )
    },

    approveEnforcement(
      reservationId: string,
      role: string,
      subjectHash: string,
      idempotencyKey = createIdempotencyKey('poc-enf-app'),
    ): Promise<EnforcementRequestView> {
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/enforcement/approve`,
        { role, subject_hash: subjectHash },
        { idempotencyKey },
      )
    },

    enableEnforcement(
      reservationId: string,
      idempotencyKey = createIdempotencyKey('poc-enf-on'),
    ): Promise<PocSessionView> {
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/enforcement/enable`,
        undefined,
        { idempotencyKey },
      )
    },

    disableEnforcement(
      reservationId: string,
      reason: string,
      idempotencyKey = createIdempotencyKey('poc-enf-off'),
    ): Promise<PocSessionView> {
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/enforcement/disable`,
        { reason },
        { idempotencyKey },
      )
    },

    createPocRun(
      reservationId: string,
      body: { stimulus_plan_id: string; seed?: number; starts_at?: string | null },
      idempotencyKey = createIdempotencyKey('poc-run-create'),
    ): Promise<RunView> {
      const payload: Record<string, unknown> = {
        stimulus_plan_id: body.stimulus_plan_id,
        seed: body.seed ?? 0,
      }
      if (body.starts_at) payload.starts_at = body.starts_at
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/runs`,
        payload,
        { idempotencyKey },
      )
    },

    startPocRun(
      runId: string,
      idempotencyKey = createIdempotencyKey('poc-run-start'),
    ): Promise<JobStatusView> {
      return client.post(`/poc/runs/${encodeURIComponent(runId)}/start`, undefined, {
        idempotencyKey,
      })
    },

    // ---- Vendor JIT Access ----
    listVendorMembers(reservationId: string): Promise<VendorMemberListResponse> {
      return client.list(
        `/poc/reservations/${encodeURIComponent(reservationId)}/vendor-members`,
        { limit: 100 },
      )
    },

    recordVendorMember(
      reservationId: string,
      principal: string,
      targets: string[],
      idempotencyKey = createIdempotencyKey('poc-vmem'),
    ): Promise<VendorMemberView> {
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/vendor-members`,
        { principal, targets },
        { idempotencyKey },
      )
    },

    listVendorGrants(reservationId: string, status?: string): Promise<VendorGrantListResponse> {
      return client.list(`/poc/reservations/${encodeURIComponent(reservationId)}/vendor-access`, {
        limit: 100,
        status,
      })
    },

    requestVendorAccess(
      reservationId: string,
      targets: string[],
      durationSeconds: number,
      idempotencyKey = createIdempotencyKey('poc-vreq'),
    ): Promise<VendorGrantView> {
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/vendor-access`,
        { targets, duration_seconds: durationSeconds },
        { idempotencyKey },
      )
    },

    approveVendorGrant(
      grantId: string,
      role = 'security_approver',
      idempotencyKey = createIdempotencyKey('poc-vapp'),
    ): Promise<VendorGrantView> {
      return client.post(
        `/poc/vendor-grants/${encodeURIComponent(grantId)}/approve`,
        { role },
        { idempotencyKey },
      )
    },

    activateVendorGrant(
      grantId: string,
      idempotencyKey = createIdempotencyKey('poc-vact'),
    ): Promise<VendorGrantView> {
      return client.post(`/poc/vendor-grants/${encodeURIComponent(grantId)}/activate`, undefined, {
        idempotencyKey,
      })
    },

    checkVendorGrant(
      grantId: string,
      target: string,
      idempotencyKey = createIdempotencyKey('poc-vchk'),
    ): Promise<VendorGrantView> {
      return client.post(
        `/poc/vendor-grants/${encodeURIComponent(grantId)}/check`,
        { target },
        { idempotencyKey },
      )
    },

    revokeVendorGrant(
      grantId: string,
      reason: string,
      idempotencyKey = createIdempotencyKey('poc-vrev'),
    ): Promise<VendorGrantView> {
      return client.post(
        `/poc/vendor-grants/${encodeURIComponent(grantId)}/revoke`,
        { reason },
        { idempotencyKey },
      )
    },

    // ---- Six-Step Closeout ----
    getCloseout(reservationId: string): Promise<CloseoutView> {
      return client.get(`/poc/reservations/${encodeURIComponent(reservationId)}/closeout`)
    },

    closeoutRevokeVendorAccess(
      reservationId: string,
      idempotencyKey = createIdempotencyKey('poc-co-1'),
    ): Promise<CloseoutView> {
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/closeout/revoke-vendor-access`,
        undefined,
        { idempotencyKey },
      )
    },

    closeoutEvidenceRetained(
      reservationId: string,
      idempotencyKey = createIdempotencyKey('poc-co-2'),
    ): Promise<CloseoutView> {
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/closeout/evidence-retained`,
        undefined,
        { idempotencyKey },
      )
    },

    closeoutRestore(
      reservationId: string,
      restoredPolicyHashes: Record<string, string> = {},
      idempotencyKey = createIdempotencyKey('poc-co-3'),
    ): Promise<CloseoutView> {
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/closeout/restore`,
        { restored_policy_hashes: restoredPolicyHashes },
        { idempotencyKey },
      )
    },

    closeoutSecretsRemoved(
      reservationId: string,
      removed: string[],
      idempotencyKey = createIdempotencyKey('poc-co-4'),
    ): Promise<CloseoutView> {
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/closeout/secrets-removed`,
        { removed },
        { idempotencyKey },
      )
    },

    closeoutLicencesRemoved(
      reservationId: string,
      removed: string[],
      idempotencyKey = createIdempotencyKey('poc-co-5'),
    ): Promise<CloseoutView> {
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/closeout/licences-removed`,
        { removed },
        { idempotencyKey },
      )
    },

    closeoutReleaseRange(
      reservationId: string,
      idempotencyKey = createIdempotencyKey('poc-co-6'),
    ): Promise<JobStatusView> {
      return client.post(
        `/poc/reservations/${encodeURIComponent(reservationId)}/closeout/release`,
        undefined,
        { idempotencyKey },
      )
    },

    // ---- Bake-offs ----
    createBakeOff(
      body: BakeOffCreatePayload,
      idempotencyKey = createIdempotencyKey('poc-bakeoff'),
    ): Promise<BakeOffView> {
      const payload: Record<string, unknown> = {
        charter_id: body.charter_id,
        candidates: body.candidates.map((c) => {
          const item: Record<string, unknown> = {
            id: c.id,
            vendor: c.vendor,
            product: c.product,
            version: c.version,
            reservation_id: c.reservation_id,
          }
          if (c.starts_at) item.starts_at = c.starts_at
          return item
        }),
        test_case_id: body.test_case_id,
        seed: body.seed ?? 0,
        enforcement_mode: body.enforcement_mode ?? 'observation',
      }
      if (body.starts_at) payload.starts_at = body.starts_at
      if (body.variant_id) payload.variant_id = body.variant_id
      return client.post('/poc/bakeoffs', payload, { idempotencyKey })
    },

    getBakeOff(bakeoffId: string): Promise<BakeOffView> {
      return client.get(`/poc/bakeoffs/${encodeURIComponent(bakeoffId)}`)
    },

    compareBakeOff(
      bakeoffId: string,
      idempotencyKey = createIdempotencyKey('poc-compare'),
    ): Promise<BakeOffReportView> {
      return client.post(`/poc/bakeoffs/${encodeURIComponent(bakeoffId)}/compare`, undefined, {
        idempotencyKey,
      })
    },
  }
}

export const operationsApi = createOperationsApi()
