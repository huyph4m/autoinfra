# Acceptance matrix (plan §13)

For each acceptance gate in plan §13 this page names the tests that demonstrate it **at mock
level** (the in-repo mock provider, the in-repo fake vCenter, and simulated generators,
emulation tools, VPN gateways and devices), and says plainly what still needs real
infrastructure. A test (`tests/e2e/test_acceptance_matrix.py`) fails if this page names a test
that does not exist, or omits a gate.

Test references are written `path::test_name`, relative to the repository root, so they can be
run directly, for example `python -m pytest tests/e2e/test_scenario1_authoring.py::test_provision_records_the_evidence_then_teardown_leaves_nothing`.

Mock-level evidence is not live evidence. Nothing below has been run against a real vCenter,
real traffic generators, a real VPN gateway or a physical appliance; the one opt-in test that
would be (`tests/e2e/test_live_vcenter_smoke.py`, see
[the live smoke runbook](runbooks/live-vcenter-smoke.md)) has not been run.

## Foundation

> Documented zones enforced by deny-by-default policy; identity, MFA, secrets, logging, scan,
> backup, monitoring, and time sync are demonstrated.

| Evidence | Tests |
|---|---|
| Deny by default: egress, roles, safety classes | `tests/policy/test_egress.py::test_default_deny_when_nothing_approved`, `tests/policy/test_authorization_matrix.py::test_roles_alone_never_grant_range_access`, `tests/policy/test_safety.py::test_prohibited_is_denied_for_every_role_combination` |
| Identity: every API route needs an identity; tenants are isolated | `tests/api/test_authorization.py::test_every_route_but_health_rejects_a_missing_identity`, `tests/api/test_authorization.py::test_other_tenants_resources_are_not_found_on_every_route`, `tests/api/test_authorization.py::test_default_settings_authenticate_nobody` |
| MFA on VPN login | `tests/e2e/test_scenario2_access.py::test_login_needs_mfa_and_ends_with_the_grant_lifetime` |
| Secrets are references, never values | `tests/stimulus/test_safety_boundary.py::test_a_secret_value_in_a_stream_spec_is_rejected`, `tests/e2e/test_live_smoke_rehearsal.py::test_the_gate_never_echoes_a_credential_value` |
| Logging: tamper-evident, append-only audit trail | `tests/audit/test_tamper.py::test_modifying_a_field_is_detected`, `tests/audit/test_tamper.py::test_no_update_or_delete_method_on_the_store`, and every e2e test ends by verifying the chain (`tests/e2e/harness.py::assert_clean_world`) |
| Monitoring: daily health check and orphan report | `tests/cli/test_cli.py::test_health_of_a_clean_deployment_is_healthy`, `tests/cli/test_cli.py::test_health_fails_on_an_orphaned_resource`, `tests/cli/test_cli.py::test_reconcile_reports_orphans_and_never_deletes` |

**Needs real infrastructure:** the identity provider (SSO and MFA are a stub: a test-header
provider and a boolean `mfa_verified`), a real secrets store, vulnerability scanning, backup and
restore of the control-plane databases, external monitoring and alerting, and time
synchronization of real hosts (`cyberrange health` lists the last as not checked).

## Orchestrator

> Authorized user creates or selects a permitted template, sees validation, receives workflow
> state, and observes safe rollback or explicit recovery after fault injection.

| Evidence | Tests |
|---|---|
| Template selection, validation, approval of an immutable revision | `tests/e2e/test_scenario1_authoring.py::test_authoring_validates_diffs_and_freezes_the_approved_revision`, `tests/cli/test_cli.py::test_validate_reports_every_error_with_exit_1` |
| Provision, readiness, teardown on the mock provider and on the fake vCenter | `tests/e2e/test_scenario1_authoring.py::test_provision_records_the_evidence_then_teardown_leaves_nothing` |
| Safe rollback after an injected partial failure | `tests/e2e/test_scenario1_authoring.py::test_a_partial_failure_rolls_back_safely` |
| Explicit operator actions when the rollback itself fails, never silent | `tests/e2e/test_scenario1_authoring.py::test_a_failed_rollback_lists_operator_actions_never_silent`, `tests/workflow/test_compensation.py::test_compensation_that_cannot_finish_stops_with_operator_actions` |
| Idempotent requests never allocate twice | `tests/api/test_idempotency.py::test_reservation_replay_allocates_once`, `tests/workflow/test_idempotency.py::test_second_provision_reuses_the_workflow_and_allocates_nothing` |
| Reset to the checkpoint, expiry teardown | `tests/workflow/test_lifecycle.py::test_reset_reverts_workloads_and_returns_to_active`, `tests/workflow/test_lifecycle.py::test_expiry_tears_down_the_range` |
| Image, configuration and adapter versions retained and pinned (plan 10.1) | `tests/e2e/test_t33_section10_clauses.py::test_image_configuration_and_adapter_versions_are_retained_and_pinned` |
| Dry-run compile from the command line | `tests/cli/test_cli.py::test_compile_is_a_dry_run_that_provisions_nothing` |
| ESXi (vCenter and distributed switch) path through the API composition | `tests/api/test_esxi_composition.py::test_esxi_range_provisions_runs_and_tears_down` |

**Needs real infrastructure:** the live vCenter path (clone from real templates, port groups on
the real distributed switch, task timeouts and retries against a real service). The opt-in
smoke test exists for this and has not been run. Its logic is rehearsed on the fake vCenter on every test run.

## Traffic and test selection

> Selected test deterministically explains tool choice, validates prerequisites and limits,
> records ground truth, and supports emergency stop plus evidence export.

| Evidence | Tests |
|---|---|
| Deterministic, explained choice of engine, with timing phases, rate caps and approval requirement | `tests/e2e/test_scenario3_testcase.py::test_the_resolver_explains_its_plan_and_the_run_scores_it`, `tests/testcases/test_resolver.py::test_resolution_is_deterministic` |
| Prerequisites: an incompatible case is rejected, a missing engine is `NEEDS_AUTHORING`, never a substitute | `tests/e2e/test_scenario3_testcase.py::test_an_incompatible_case_is_rejected_and_cannot_be_run`, `tests/e2e/test_scenario3_testcase.py::test_a_missing_engine_is_needs_authoring_never_a_substitute`, `tests/testcases/test_resolver.py::test_shipped_rules_declare_no_fallback_so_a_missing_engine_needs_authoring` |
| Limits and approved content only | `tests/stimulus/test_allowlist.py::test_unapproved_trex_profile_is_rejected`, `tests/runs/test_monitors.py::test_path_violation_stops_revokes_identity_isolates_source_and_retains_evidence` |
| Ground truth, phases, one correlation ID, scorecard validity (never pass or fail) | `tests/e2e/test_scenario3_testcase.py::test_the_resolver_explains_its_plan_and_the_run_scores_it`, `tests/runs/test_happy_path.py::test_every_adapter_call_and_artifact_carries_the_one_correlation_id` |
| A monitor stops (path, target health) or stops or pauses (telemetry, time sync) the phase and invalidates the run, keeping the evidence (plan 10.3) | `tests/e2e/test_t33_section10_clauses.py::test_a_monitor_stops_the_run_invalidates_it_and_keeps_the_evidence` |
| Atomic Red Team and Caldera act only on range-owned endpoints with no external route (plan 10.3) | `tests/e2e/test_t33_section10_clauses.py::test_endpoint_engines_run_only_against_range_owned_endpoints`, `tests/e2e/test_t33_section10_clauses.py::test_an_endpoint_that_is_not_range_owned_is_never_a_target`, `tests/e2e/test_t33_section10_clauses.py::test_an_external_enclave_cannot_be_attached_without_an_explicit_egress_and_tunnel` |
| Emergency stop keeps the evidence and is never a valid result | `tests/e2e/test_scenario3_testcase.py::test_a_stop_mid_run_is_never_valid_and_keeps_the_evidence`, `tests/api/test_emergency_stop.py::test_stop_halts_a_running_run_and_keeps_its_evidence` |
| Evidence export verifies off-line; tampering is detected | `tests/e2e/test_scenario3_testcase.py::test_the_resolver_explains_its_plan_and_the_run_scores_it`, `tests/cli/test_cli.py::test_scenario_run_produces_a_verifiable_evidence_package`, `tests/cli/test_cli.py::test_verify_detects_a_tampered_artifact`, `tests/evidence/test_package.py::test_truncated_zip_reports_not_ok_instead_of_raising` |
| Every shipped case resolves on a shipped template | `tests/e2e/test_template_to_run.py::test_every_shipped_test_case_is_compatible_with_an_instantiated_shipped_template` |

**Needs real infrastructure:** real TRex, Ostinato, Atomic Red Team and Caldera instances and a
real device under test. Every engine here is a simulated driver that returns counters; no
packet is sent and no technique is executed. Rate caps, target health and telemetry loss are
simulated signals.

## POC

> DUT placement, management/data separation, bypass or rollback, scorecard, version pinning,
> and reproducible evidence package are demonstrated.

| Evidence | Tests |
|---|---|
| Charter gates everything; two approvers; an unapproved charter provisions nothing | `tests/e2e/test_scenario4_bakeoff.py::test_two_candidates_are_compared_on_one_pinned_manifest`, `tests/poc/test_charter.py::test_charter_is_not_approved_until_both_approvers_approve` |
| DUT placement and management/data separation checked by blueprint gates | `tests/poc/test_blueprints.py::test_shipped_templates_pass_their_design_gates`, `tests/poc/test_blueprints.py::test_ips_gate_fails_when_a_bypass_path_exists` |
| Bypass and fail mode agreed and observed before enforcement | `tests/poc/test_blueprints.py::test_ips_enforcement_stage_checks_the_observed_bypass_test` (the only test of this behaviour; the bake-off e2e test is cited below for drift, not for bypass) |
| Stop on a boundary crossing, a target-health breach or an evidence-collection failure (plan 10.4) | `tests/e2e/test_t33_section10_clauses.py::test_a_monitor_stops_the_run_invalidates_it_and_keeps_the_evidence` (cases `path`, `target health`, `telemetry`) |
| Product baseline drift stops further runs | `tests/e2e/test_scenario4_bakeoff.py::test_a_run_outside_the_charter_creates_nothing_and_drift_stops_runs` |
| Configuration drift during a run (topology, adapter pin, engine profile) stops it immediately, marks it invalid and keeps the evidence (plan 10.4) | `tests/e2e/test_t34_pre_real_infra.py::test_configuration_drift_stops_the_run_and_keeps_the_evidence`, `tests/runs/test_monitors.py::test_config_drift_stops_the_run_immediately_and_invalidates_it`, `tests/runs/test_monitors.py::test_out_of_band_profile_change_is_detected_as_drift_and_stops_the_run` |
| An evidence-store failure mid-run stops the run, it is `invalid` (never pass or fail), and evidence already collected is kept (plan 10.4) | `tests/e2e/test_t34_pre_real_infra.py::test_an_evidence_store_failure_mid_run_stops_it_invalid_and_loses_nothing`, `tests/runs/test_t34_store_failure.py::test_a_store_that_fails_mid_stimulus_stops_the_run_and_keeps_the_evidence`, `tests/runs/test_t34_store_failure.py::test_a_store_that_dies_at_any_write_still_closes_invalid_with_the_package` |
| Two candidates, one pinned manifest, separate ranges, one comparison | `tests/e2e/test_scenario4_bakeoff.py::test_two_candidates_are_compared_on_one_pinned_manifest`, `tests/poc/test_bakeoff.py::test_candidates_get_manifests_identical_in_every_pinned_field`, `tests/poc/test_bakeoff.py::test_comparison_refuses_non_valid_evidence` |
| Overlapping address space, NAT and MTU are checked before a tunnel exists (plan 10.5) | `tests/e2e/test_t33_site_to_site.py::test_overlapping_address_space_is_refused_unless_a_usable_nat_covers_it`, `tests/e2e/test_t33_site_to_site.py::test_an_unusable_tunnel_mtu_is_refused_and_creates_nothing` |
| Version pinning and signed run manifest | `tests/runs/test_manifest.py::test_manifest_pins_what_determines_the_run`, `tests/runs/test_manifest.py::test_any_field_change_breaks_the_signature` |
| Reproducible evidence package | `tests/cli/test_cli.py::test_scenario_run_is_reproducible` |
| Closeout order: vendor access, evidence, restore, secrets and licences, release | `tests/poc/test_closeout.py::test_nothing_proceeds_before_vendor_access_is_revoked`, `tests/poc/test_closeout.py::test_the_range_is_never_released_with_an_open_item` |
| Site-to-site: exact route matrix, default-deny, withdraw routes before credentials, fail closed | `tests/e2e/test_scenario5_site_to_site.py::test_a_broad_or_unsafe_matrix_is_refused_and_creates_nothing`, `tests/e2e/test_scenario5_site_to_site.py::test_the_remote_reaches_only_the_approved_ingress_and_teardown_withdraws_first`, `tests/e2e/test_scenario5_site_to_site.py::test_an_unapproved_reachable_path_withdraws_the_routes_and_blocks_activation`, `tests/e2e/test_scenario5_site_to_site.py::test_an_unexpected_advertisement_mid_run_pauses_the_tunnel_before_investigation`, `tests/e2e/test_scenario5_site_to_site.py::test_a_failed_route_withdrawal_keeps_the_firewall_and_blocks_the_release` |

**Needs real infrastructure:** a real security product in the path (its logs, policy state and
fail-open or fail-closed behaviour), a real partner tunnel (WireGuard or OpenVPN endpoints, MTU
and route advertisement as a router would behave), and real vendor management access. The
bypass test is recorded by an operator reading; nothing here pulls power from an appliance.
The site-to-site scenario runs on a compositional harness (`tests/e2e/test_site_to_site.py`)
because the API composition does not yet register the access adapter or a route-matrix source.

## Access

> Individual users receive role-appropriate, expiring routes; trainees cannot reach other
> tenants, control plane, or unapproved management networks.

| Evidence | Tests |
|---|---|
| Role-appropriate routes, no default route, one jump host per trainee | `tests/e2e/test_scenario2_access.py::test_grants_carry_only_assigned_routes_and_isolate_users`, `tests/access/test_grants.py::test_trainee_grant_has_only_assigned_routes` |
| Management, default, broad and foreign routes are refused and audited | `tests/e2e/test_scenario2_access.py::test_requests_outside_the_allowlist_are_refused_and_audited`, `tests/access/test_grants.py::test_management_target_is_never_granted` |
| Expiring access: sweep, session end, no config after expiry | `tests/e2e/test_scenario2_access.py::test_login_needs_mfa_and_ends_with_the_grant_lifetime`, `tests/access/test_grants.py::test_grant_never_outlives_the_reservation_window` |
| Emergency disconnect and quarantine keep the evidence, over the served API (RBAC-gated, tenant-scoped, idempotent, audited) | `tests/e2e/test_t33_section10_clauses.py::test_the_emergency_route_disconnects_users_and_quarantines_the_served_lab`, `tests/api/test_t33_emergency.py::test_an_operator_cuts_every_session_and_grant_and_quarantines`, `tests/api/test_t33_emergency.py::test_the_route_only_cuts_access_and_touches_nothing_else`, `tests/api/test_t33_emergency.py::test_a_foreign_and_a_missing_reservation_are_the_same_404`, `tests/api/test_t33_emergency.py::test_repeating_it_is_a_no_op_with_or_without_a_key`, `tests/e2e/test_scenario2_access.py::test_emergency_disconnect_quarantines_without_deleting_evidence`, `tests/access/test_emergency.py::test_emergency_disconnect_revokes_all_and_quarantines` |
| Lifting a quarantine over the API: tenant admin and security approver only (never the trainer whose lab it is), reasoned, audited, tenant-scoped, idempotent, restores no grant | `tests/api/test_t34_quarantine_lift.py::test_the_member_trainer_whose_lab_is_quarantined_can_never_lift_it`, `tests/api/test_t34_quarantine_lift.py::test_lifting_restores_no_grant_access_must_be_requested_again`, `tests/api/test_t34_quarantine_lift.py::test_a_repeat_lift_is_a_no_op_and_keeps_the_first_lift_record`, `tests/api/test_t34_quarantine_lift.py::test_a_foreign_and_a_missing_reservation_are_the_same_404`, `tests/e2e/test_t34_pre_real_infra.py::test_a_quarantine_is_lifted_over_the_api_by_an_authority_and_restores_no_grant`, `tests/policy/test_authorization_matrix.py::test_table_covers_every_action` |
| Source-address validation on every grant (plan 10.2) | `tests/e2e/test_t33_section10_clauses.py::test_every_grant_is_pinned_to_its_own_source_address` |
| Bandwidth limits recorded, written into the gateway peer and capped (plan 10.2) | `tests/e2e/test_t33_section10_clauses.py::test_bandwidth_limits_are_recorded_enforced_in_the_gateway_peer_and_capped` |
| Grantees recorded at reservation creation are charged to the quota and may name only grantable nodes | `tests/api/test_t32_access_grants.py::test_access_grants_on_create_count_against_the_access_grant_quota`, `tests/api/test_t32_access_grants.py::test_a_grantee_cannot_name_a_node_an_access_scope_cannot_grant` |
| Access revoked before addresses are released | `tests/e2e/test_scenario2_access.py::test_teardown_revokes_access_before_releasing_addresses`, `tests/workflow/test_access_revocation_order.py::test_teardown_revokes_grants_and_tunnels_before_any_removal` |
| A lab that failed to provision stays inaccessible | `tests/e2e/test_scenario2_access.py::test_a_range_that_failed_provisioning_stays_inaccessible` |
| Cross-tenant isolation at the API | `tests/api/test_authorization.py::test_cross_tenant_probes_are_audited_without_leaking` |

**Needs real infrastructure:** a real WireGuard or OpenVPN gateway enforcing the route and
firewall policy (here the gateway is a recording backend and keys are `FAKE-` strings). Source-address
validation and bandwidth limits are asserted in the gateway peer configuration the platform
renders (one `/32` accepted per peer; a Mbit/s limit line), not on a real network or interface.
A reservation created through the API records its cohort (`access_grants`, T32), and each
recorded trainee requests their own grant through the API
(`tests/e2e/test_scenario2_access.py::test_trainees_recorded_at_reservation_creation_request_their_own_access_through_the_api`);
the route and lifetime assertions still issue grants at the service level. The emergency
disconnect, the quarantine and its lift are API routes (T33, T34).

## Not yet demonstrated

Plan section 10 clauses that the platform does not yet demonstrate, even at mock level. This
list is deliberately blunt; a clause leaves it only when a test above covers it.

- **10.2 / 10.5 enforcement on a real data plane.** Bandwidth, source-address validation, MTU
  and NAT are checked and recorded as configuration; nothing here shapes or filters a packet.

## Pilot exit

> Two representative user groups complete request-to-teardown workflow; high-risk defects are
> remediated or accepted; operations use runbooks successfully.

| Evidence | Tests |
|---|---|
| Request-to-teardown for every shipped template, for several groups | `tests/e2e/test_template_to_run.py::test_template_instantiates_resolves_runs_and_tears_down`, `tests/api/test_end_to_end.py::test_template_to_teardown` |
| Every scenario ends with nothing left and a verifying audit chain | `tests/e2e/harness.py::assert_clean_world`, `tests/e2e/test_scenario5_site_to_site.py::assert_poc_clean` |
| Runbook commands are real: every command in them runs, every API call exists | `tests/e2e/test_runbooks.py::test_every_runbook_cli_command_runs_in_dry_run_mode`, `tests/e2e/test_runbooks.py::test_every_runbook_api_call_names_a_real_route` |

**Needs real infrastructure and people:** the pilot exit is not a software test. It needs two
real user groups to complete the workflow on real infrastructure, an accepted defect register,
and operators who have followed the runbooks on a live deployment. The runbooks have been
checked only for command validity, not by an operator.
