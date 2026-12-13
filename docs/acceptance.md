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
| Every scenario ends with nothing left and a verifying audit chain | `tests/e2e/harness.py::assert_clean_world`, `tests/e2e/test_scenario5_site_to_site.py::assert_poc_clean`, `tests/e2e/targets/harness.py::assert_target_clean` |
| Runbook commands are real: every command in them runs, every API call exists | `tests/e2e/test_runbooks.py::test_every_runbook_cli_command_runs_in_dry_run_mode`, `tests/e2e/test_runbooks.py::test_every_runbook_api_call_names_a_real_route`, `tests/e2e/targets/test_runbooks_targets.py::test_target_runbook_cli_snippets_execute_in_dry_run_mode`, `tests/e2e/targets/test_runbooks_targets.py::test_backup_and_restore_runbook_roundtrip_on_sqlite_deployment` |

**Needs real infrastructure and people:** the pilot exit is not a software test. It needs two
real user groups to complete the workflow on real infrastructure, an accepted defect register,
and operators who have followed the runbooks on a live deployment. The runbooks have been
checked only for command validity, not by an operator.

## Revision 2 target requirements (TR-1 to TR-11)

For each Revision 2 target requirement (`docs/tasks/BACKLOG.md`, TR-1 to TR-11), the table below
names the automated end-to-end, API, CLI, and browser milestone tests that prove it on the
simulated provider and simulated IaC engine, and states explicitly what still needs real
infrastructure. Verified automatically by `tests/e2e/targets/test_acceptance_matrix.py`.

| Target | Requirement | Automated tests proving it | Still needs real infrastructure |
|---|---|---|---|
| TR-1 | Provision scenarios on the platform from approved node definitions | `tests/e2e/targets/test_targets.py::test_target_a_scenario_lifecycle_with_provisioning_fault`, `tests/e2e/targets/test_targets.py::test_target_b_node_definition_register_approve_launch_and_destroy`, `tests/e2e/test_vcenter_iac_path.py::test_full_path_on_the_fake_vcenter_leaves_nothing_behind`, `tests/e2e/test_vcenter_iac_path.py::test_teardown_order_nics_then_port_groups_then_the_vlan_release`, `tests/iac/test_plan_nic_verification.py::test_vm_nic_attached_to_uplink_portgroup_is_rejected_at_plan_time_unless_egress_approved`, `tests/workflow/test_context_connections.py::test_workflow_populates_context_connections_replacing_realiser_default_connection` | One opt-in run on the owner's live vCenter with the pinned OpenTofu 1.8 binary and local provider mirror (see `docs/runbooks/vcenter.md` and `docs/runbooks/iac.md`). |
| TR-2 | Create scenarios by drag and drop in the n8n-style visual canvas designer | `tests/e2e/targets/test_targets.py::test_target_a_scenario_lifecycle_with_provisioning_fault`, `tests/api/scenarios/test_scenarios_api.py::test_create_rename_retag_duplicate_archive_restore`, `tests/cli/test_operator_cli.py::test_cli_scenarios_list_get_validate_success_and_failure`, and browser milestone suite `frontend/e2e/milestones/milestones.spec.ts` | Nothing (visual authoring, handle connection, node inspector, and validation are pure browser and control-plane logic). |
| TR-3 | Manage scenarios (list, search, tag, duplicate, version, approve, archive, export, import) | `tests/api/scenarios/test_scenarios_api.py::test_create_rename_retag_duplicate_archive_restore`, `tests/api/scenarios/test_scenarios_api.py::test_create_is_idempotent_by_key`, `tests/cli/test_operator_cli.py::test_cli_scenarios_list_get_validate_success_and_failure`, `tests/e2e/targets/test_targets.py::test_target_a_scenario_lifecycle_with_provisioning_fault` | Nothing (scenario lifecycle, optimistic concurrency, sharing rights, and YAML package import/export are self-contained). |
| TR-4 | Manage scenario instances and their lifecycle (launch, suspend, resume, extend, reset, tear down) | `tests/e2e/targets/test_targets.py::test_target_a_scenario_lifecycle_with_provisioning_fault`, `tests/api/instances/test_instances_api.py::test_launch_answers_202_with_a_job_and_reaches_active`, `tests/api/instances/test_instances_api.py::test_operations_over_http`, `tests/api/instances/test_instances_api.py::test_extend_over_http_and_the_permission_it_needs`, `tests/cli/test_operator_cli.py::test_cli_instances_list_get_sweep_teardown_success_and_failure`, and `frontend/e2e/milestones/milestones.spec.ts` | Suspend, resume, and snapshot reset against real guest virtual machines on the owner's vCenter (`T57` opt-in live suite). |
| TR-5 | Define nodes (switch, router, firewall, WAF, proxy, VM, container, workstation) as infrastructure as code | `tests/e2e/targets/test_targets.py::test_target_b_node_definition_register_approve_launch_and_destroy`, `tests/api/definitions/test_definitions_api.py::test_the_lifecycle_over_http`, `tests/cli/test_operator_cli.py::test_cli_definitions_list_get_verify_success_and_failure`, `tests/iac/test_plan_nic_verification.py::test_unreadable_opentofu_plan_summary_fails_closed_before_apply` | Executing approved definitions with pinned live OpenTofu 1.8, ansible-core 2.17, and Docker Compose v2 binaries on an isolated worker host (`T52` opt-in live suite). |
| TR-6 | Knowledge center: store and share scenarios, demo scripts, and demo videos | `tests/e2e/targets/test_targets.py::test_target_c_knowledge_center_publish_share_use_and_launch`, `tests/api/knowledge/test_library_api.py::test_visibility_follows_the_audience_and_right_on_every_read_path`, `tests/api/knowledge/test_library_api.py::test_video_download_supports_range_requests`, `tests/api/knowledge/test_library_api.py::test_an_external_video_link_is_stored_and_never_fetched`, `tests/api/knowledge/test_library_api.py::test_search_by_title_tag_and_script_text_with_filters_in_stable_order`, and `frontend/e2e/milestones/milestones.spec.ts` | Nothing (content sniffing, HTTP Range streaming, external URL non-fetch, and audience sharing are self-contained). |
| TR-7 | Manage users (invite, accept, edit, disable, review sessions) | `tests/e2e/targets/test_targets.py::test_target_d_user_role_assignment_connection_and_refused_launch_when_down`, `tests/api/identity/test_users.py::test_invite_accept_and_sign_in_end_to_end`, `tests/api/identity/test_users.py::test_a_weak_password_is_refused_without_burning_the_token`, and `frontend/e2e/milestones/milestones.spec.ts` | Enterprise OIDC / SSO identity provider federation (`T65`, gated on owner issuer configuration and approved token-verification dependency per decision D9). |
| TR-8 | Manage connections with write-only `secret://` credential references | `tests/e2e/targets/test_targets.py::test_target_d_user_role_assignment_connection_and_refused_launch_when_down`, `tests/api/connections/test_connections_api.py::test_create_returns_201_with_location_and_a_view_without_a_secret`, `tests/api/connections/test_connections_api.py::test_rotation_requires_the_new_version_and_moves_new_launches_to_it`, `tests/cli/test_operator_cli.py::test_cli_connections_list_get_test_rotate_disable_enable_and_no_secret_leak`, and `frontend/e2e/milestones/milestones.spec.ts` | Live TLS test-connection probes and secret rotation against the owner's production vCenter and WireGuard management agent. |
| TR-9 | Manage roles and permissions from the permission catalog | `tests/e2e/targets/test_targets.py::test_target_d_user_role_assignment_connection_and_refused_launch_when_down`, `tests/e2e/targets/test_targets.py::test_target_b_node_definition_register_approve_launch_and_destroy`, `tests/api/rbac/test_rbac_api.py::test_the_catalog_is_read_only_grouped_by_area_and_complete`, `tests/api/rbac/test_rbac_api.py::test_builtin_roles_are_listed_and_read_only`, and `frontend/e2e/milestones/milestones.spec.ts` | Nothing (custom role creation, non-escalation guards, and scoped assignments are enforced in-process). |
| TR-10 | Manage integration health and refuse launches onto unavailable integrations | `tests/e2e/targets/test_targets.py::test_target_d_user_role_assignment_connection_and_refused_launch_when_down`, `tests/api/integrations/test_integrations_api.py::test_simulated_integration_moves_down_and_back_over_the_api`, `tests/api/instances/test_instances_api.py::test_launch_onto_an_integration_in_maintenance_is_refused` | Scheduled background probes against the owner's live vCenter and live WireGuard gateway endpoints. |
| TR-11 | Live operations dashboard (scenarios, running instances, VPN connections, active users, capacity/quotas) | `tests/e2e/targets/test_targets.py::test_target_e_dashboard_figures_match_services_after_a_through_d`, `tests/api/dashboard/test_dashboard_api.py::test_summary_and_stream_over_http_across_tenants_and_lifecycle`, `tests/api/vpn/test_vpn_api.py::test_list_follows_the_shared_contract_and_shows_connection_state`, `tests/compiler/test_vpn_gateway_grants.py::test_compiler_emits_access_grant_steps_with_vpn_gateway_connection_and_provisions_peers`, and `frontend/e2e/milestones/milestones.spec.ts` | Live WireGuard peer handshake telemetry from the production VPN gateway daemon (`T56` opt-in live adapter). |

## Revision 3 target requirements (TR-12 to TR-16)

For each Revision 3 target requirement (`docs/tasks/BACKLOG.md`, TR-12 to TR-16; amendment A4),
the table below names the automated end-to-end, API, CLI, and browser milestone tests that prove
it on the simulated provider and fake vCenter monitoring reader, and states explicitly what still
needs real infrastructure. Verified automatically by `tests/e2e/targets/test_acceptance_matrix.py`.

| Target | Requirement | Automated tests proving it | Still needs real infrastructure |
|---|---|---|---|
| TR-12 | One Settings area handles platform setup and configuration | `tests/api/platform_settings/test_platform_settings_api.py::test_settings_list_follows_list_conventions_and_groups_by_page`, `tests/api/platform_settings/test_platform_settings_api.py::test_rbac_session_flow_with_real_rbac_role_source`, `tests/api/virtualization/test_virtualization_api.py::test_platform_types_and_list_contract`, `tests/api/virtualization/test_virtualization_api.py::test_setup_lifecycle_probe_idempotency_poll_and_delete`, and browser suites `frontend/e2e/settings/settings.spec.ts`, `frontend/e2e/settings/virtualization.spec.ts`, `frontend/e2e/milestones/revision3.spec.ts` | One real vCenter virtualization platform added with the three-step wizard in the opt-in run (see `docs/runbooks/vcenter-monitoring.md`); write-only credential entry into an encrypted store (`T72`) remains gated on owner decision D18. |
| TR-13 | Configuration variables are managed in Settings | `tests/e2e/targets/test_revision3_targets.py::test_target_f_settings_live_and_restart_apply_status_and_audit`, `tests/e2e/targets/test_revision3_targets.py::test_configuration_reference_describes_settings_area_d19_precedence_and_deployment_items`, `tests/platform_settings/test_catalog_coverage.py::test_every_settings_field_and_env_var_is_in_catalog_and_vice_versa`, `tests/platform_settings/test_service_and_precedence.py::test_precedence_d19_and_single_startup_override_log`, `tests/platform_settings/test_live_settings.py::test_health_scheduler_and_instance_sweeper_start_stop_period_and_100_toggles_without_leak`, `tests/platform_settings/test_live_settings.py::test_restart_class_items_keep_old_effective_value_and_are_listed_in_pending_restarts`, `tests/cli/test_settings_cli.py::test_cli_settings_unset_recovers_deployment_stopped_by_invalid_stored_value`, `tests/deploy/test_configuration_reference.py::test_the_checked_in_reference_is_exactly_the_generated_one`, and `frontend/e2e/settings/settings.spec.ts`, `frontend/e2e/milestones/revision3.spec.ts` | Nothing (catalog completeness, D19 precedence, live vs. restart application, audit events, and offline CLI recovery are self-contained). |
| TR-14 | Virtualization monitoring | `tests/e2e/targets/test_revision3_targets.py::test_target_g_virtualization_platform_poll_launch_dashboard_and_teardown`, `tests/providers/esxi/test_monitor_pyvmomi.py::test_every_vsphere_call_is_on_the_explicit_read_only_allow_list`, `tests/virtualization/test_service_and_collector.py::test_multi_tenant_vm_ownership_mapping_visibility_and_store_budget`, `tests/virtualization/test_history_and_issues.py::test_c3_all_ten_issue_rules_fire_on_condition_and_clear_when_resolved`, `tests/api/virtualization/test_virtualization_monitoring_api.py::test_summary_tree_detail_utilization_issues_and_events_endpoints`, `tests/api/dashboard/test_dashboard_api.py::test_virtualization_capacity_provisioned_vms_and_poll_sse_over_http`, and `frontend/e2e/virtualization/virtualization.spec.ts`, `frontend/e2e/dashboard/virtualization-widgets.spec.ts`, `frontend/e2e/milestones/revision3.spec.ts` | One read-only poll of the owner's live vCenter (`tests/providers/esxi/test_live_vcenter_monitor.py::test_live_vcenter_read_only_monitor_snapshot`, opt-in behind `CYBERRANGE_LIVE_VCENTER_MONITOR=1`; see `docs/runbooks/vcenter-monitoring.md`). |
| TR-15 | Four kinds of knowledge asset | `tests/e2e/targets/test_revision3_targets.py::test_target_h_knowledge_center_four_kinds_share_read_and_isolation`, `tests/api/knowledge/test_kinds_api.py::test_blog_lifecycle_blocks_safe_html_and_asset_checks_over_api`, `tests/api/knowledge/test_kinds_api.py::test_video_demo_chapters_and_non_scenario_use_launch_refusals`, `tests/api/knowledge/test_kinds_api.py::test_search_counts_related_entries_and_list_contract_across_kinds`, `tests/api/knowledge/test_office_presentations_api.py::test_api_refuses_forbidden_or_mismatched_office_uploads_before_storing`, `tests/api/knowledge/test_office_presentations_api.py::test_presentation_and_docx_end_to_end_lifecycle_search_range_headers_and_no_proc_or_net`, and `frontend/e2e/knowledge/blog_and_video_demo.spec.ts`, `frontend/e2e/knowledge/presentation.spec.ts` | Nothing (all four entry kinds, immutable versioning, audience sharing, search, and stdlib OOXML container screening and outline extraction are self-contained). |
| TR-16 | Knowledge Center UX with an editor per kind | `tests/e2e/targets/test_revision3_targets.py::test_target_h_knowledge_center_four_kinds_share_read_and_isolation`, `tests/api/knowledge/test_kinds_api.py::test_search_counts_related_entries_and_list_contract_across_kinds`, `tests/api/knowledge/test_office_presentations_api.py::test_presentation_and_docx_end_to_end_lifecycle_search_range_headers_and_no_proc_or_net`, and browser suites `frontend/e2e/knowledge/knowledge.spec.ts`, `frontend/e2e/knowledge/blog_and_video_demo.spec.ts`, `frontend/e2e/knowledge/presentation.spec.ts`, `frontend/e2e/milestones/revision3.spec.ts` | Nothing (kind tabs, URL-persisted filters, entry workspace, per-kind editors and readers, programmatic form labels, and light/dark WCAG A/AA checks are pure browser and control-plane logic). |
