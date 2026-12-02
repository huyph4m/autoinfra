<table>
<colgroup>
<col style="width: 30%" />
<col style="width: 39%" />
<col style="width: 30%" />
</colgroup>
<thead>
<tr class="header">
<th><p><strong>STATUS</strong></p>
<p>Proposed</p></th>
<th><p><strong>OWNER</strong></p>
<p>Implementation sponsor to be assigned</p></th>
<th><p><strong>LAST UPDATED</strong></p>
<p>15 September 2026</p></th>
</tr>
</thead>
<tbody>
</tbody>
</table>

| **Authors**           | Project team to be assigned                                                                                                       |
|-----------------------|-----------------------------------------------------------------------------------------------------------------------------------|
| **Reviewers**         | Security, network, platform, POC, and training leads                                                                              |
| **Related documents** | Architecture decision record, delivery backlog, security review, and POC runbooks.                                                |
| **Scope**             | Self-built, vendor-neutral range for orchestration, traffic and adversary-emulation integration, VPN access, and repeatable POCs. |

# 1. Executive Summary

**Recommended direction.** Build a vendor-neutral cyber range around a
canonical topology model, a durable orchestration workflow, and a
governed test-case catalog. Start with a single-site MVP that supports a
focused component catalog, three reusable topology templates, native
integrations for TRex, Ostinato, Atomic Red Team, and MITRE Caldera,
role-restricted VPN access, and one repeatable IPS or NGFW
proof-of-concept path.

The platform will replace one-off lab builds with an isolated,
time-bound, auditable service for training, security validation, and
live-fire POCs. Users will compose or select an approved topology,
reserve the necessary virtual and physical resources, automatically
provision the environment, select a test case, and receive an
explainable plan for the benign traffic, crafted packets, or endpoint
behavior needed to exercise the designated control. All execution and
evidence will be tied to immutable topology, test-case, adapter, and
configuration versions.

The plan deliberately does not seek feature parity with a mature
commercial orchestration suite in its first release. The MVP should
prove the operating model: safe isolation, repeatable deployment and
cleanup, useful traffic and endpoint emulation, defensible evidence, and
a controlled POC experience. Subsequent releases can add more providers,
physical device automation, multi-site scheduling, high availability,
and a broader adapter ecosystem.

## Reading Guide

Sections 2 through 9 define the target platform and its principal
capabilities. Section 10 provides topology and data-flow plans for every
core use case. The remaining sections set delivery, security,
operational, and governance gates so the range can become a service
rather than a collection of labs.

# 2. Scope Goals and Design Principles

| **Goals**                                                                                                                                         | **Non Goals**                                                                                                              |
|---------------------------------------------------------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------|
| Let authorized users create and run approved isolated ranges through templates and a visual topology designer.                                    | Do not recreate every feature of Quali CloudShell or offer unrestricted arbitrary infrastructure orchestration in the MVP. |
| Provision compute, networks, appliances, endpoint agents, traffic engines, observability, access, reset, and teardown through a common lifecycle. | Do not permit unbounded self-service use without quotas, reservation windows, approval gates, and cleanup policy.          |
| Resolve a fine-grained test case into the correct approved mix of traffic generation and endpoint behavior tools.                                 | Do not let a missing mapping silently substitute an unreviewed tool, profile, target, or external route.                   |
| Provide repeatable bake-off and live-fire POC paths for inline, passive, endpoint, and database controls.                                         | Do not attach arbitrary production networks, destructive content, or unrestricted Internet egress to a range.              |

## Design Principles

> **•** Treat a range as a tenant-scoped, leased experiment: it has a
> named owner, policy classification, expiry, run manifest, audit trail,
> and cleanup result.
>
> **•** Keep control, management, access, lab data, and evidence paths
> separate. High-rate test packets must never traverse the orchestration
> control plane.
>
> **•** Store declared intent as a versioned graph and compile it into a
> provider-specific execution plan. The visual canvas is not the source
> of truth.
>
> **•** Make test selection deterministic and explainable. Every
> selected adapter, profile, limitation, fallback, and safety gate must
> be visible before execution.
>
> **•** Treat attack-emulation content as governed content. Use only
> approved, non-destructive actions against named range-owned endpoints
> or a formally designated POC enclave.
>
> **•** Prefer re-provisioning and immutable templates over manually
> recovering drifted or contaminated lab workloads.

## Planning Assumptions to Confirm During Discovery

| **Assumption or Decision**               | **Why It Matters**                                                                              | **Discovery Output**                                                                                      |
|------------------------------------------|-------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------|
| Initial hosting model and primary site   | Controls provider adapters, capacity, routing, appliance placement, and operational support.    | Site inventory, capacity model, landing-zone decision, and device API assessment.                         |
| Isolation tier and data policy           | Determines tenant design, approval gates, logging, egress, data retention, and POC eligibility. | Tenant boundary model, data classification, safety policy, and threat model.                              |
| First POC priority                       | Focuses content investment and the first topology templates.                                    | Select IPS or NGFW as the primary inline pilot; identify follow-on IDS, EDR, and database firewall scope. |
| Identity, MFA, PKI, and secrets standard | Determines trusted user and adapter access paths.                                               | SSO integration, access roles, certificate model, secret references, and audit requirements.              |

# 3. Target Architecture


*Figure 1. Reference architecture for the cyber range platform.*

The central platform owns intent, policy, scheduling, workflow state,
approval, and evidence. Site agents and adapters execute approved
actions at the relevant lab site through outbound mutually authenticated
control channels. This keeps the central service out of the
packet-forwarding path and limits inbound management exposure to
execution environments.

## Architecture Planes

| **Plane**  | **Components**                                                                                      | **Security Rule**                                                                                                |
|------------|-----------------------------------------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------|
| Management | Privileged administrators, CI/CD, secrets, hypervisor and switch management.                        | Never shared with trainees, vendors, or test traffic. Reachable only through approved privileged paths.          |
| Control    | Portal, APIs, policy, scheduler, topology compiler, workflow engine, site agents, adapter registry. | mTLS, short-lived credentials, tenant-aware authorization, and immutable audit events.                           |
| Lab data   | Traffic engines, emulators, DUTs, target applications, endpoints, databases, and network links.     | Carries only approved test packets inside a range. Default-deny egress and no transit through the control plane. |
| Access     | WireGuard or OpenVPN gateways, per-range routes, private DNS, jump hosts.                           | Routes and privileges are time-bound and limited to the recipient reservation.                                   |
| Evidence   | Packet/flow copies, endpoint telemetry, device logs, metrics, object storage, scorecards.           | Out of band from enforcement paths; tenant-protected, integrity-hashed, and retained by policy.                  |


*Figure 2. Logical lab topology and separation of access, control, test,
and evidence paths.*

## Core Platform Components

| **Component**                    | **Responsibility**                                                                             | **Primary State**                          | **Failure Behavior**                                                                        |
|----------------------------------|------------------------------------------------------------------------------------------------|--------------------------------------------|---------------------------------------------------------------------------------------------|
| Portal and visual designer       | Create blueprints, reservations, test selections, approvals, and visibility.                   | Blueprint draft and user session.          | Read-only degradation is acceptable; do not issue untracked provider commands.              |
| Topology service and compiler    | Validate graph semantics, resolve logical roles, placement, IPAM, links, and execution order.  | Versioned topology and compiled plan.      | Reject invalid plans before side effects. Preserve diagnostics and source revision.         |
| Reservation and workflow engine  | Lease resources, orchestrate provisioning, retries, compensation, expiry, reset, and teardown. | Durable job state and idempotency keys.    | Resume or compensate safely; never destroy resources outside the run manifest.              |
| Adapter runner and site agent    | Translate normalized commands to provider, device, access, generator, and collector APIs.      | Scoped execution receipts.                 | Fail closed; report structured error and invoke approved cleanup or operator action.        |
| Test resolver and run controller | Bind test requirements to eligible tools, timing phases, and telemetry assertions.             | Signed run manifest and timeline.          | Stop in needs-authoring or approval-required state rather than make an opaque substitution. |
| Evidence and score service       | Collect, hash, correlate, qualify, score, retain, and export evidence.                         | Artifacts, hashes, scorecard, audit trail. | Mark the result invalid or partial when evidence is incomplete; preserve raw artifacts.     |

# 4. Orchestrator Layer Build Plan

**Product boundary.** Build a self-owned orchestration layer that
coordinates existing compute, network, appliance, VPN, traffic, and
telemetry systems through adapters. It should not replace hypervisors,
programmable network fabrics, or vendor management systems; it should
compile approved range intent into controlled actions across them.

## 4.1 Topology Authoring Experience

> **•** Offer a browser canvas with a component palette for virtual
> machines, containers, networks, routers, switches, VLANs or VRFs,
> security appliances, traffic sources, target workloads, sensors,
> collectors, and access gateways.
>
> **•** Use typed ports and typed links: Layer 2 segment, routed link,
> inline forwarding path, TAP or SPAN mirror, out-of-band management
> link, and encrypted site-to-site link.
>
> **•** Provide templates for trainee sandbox, inline firewall or IPS,
> passive IDS, NGFW, EDR, database firewall, and live-fire POC.
> Variables expose only approved change points such as cohort size,
> duration, DUT mode, port speed, and traffic scale.
>
> **•** Validate unsupported connections, overlapping subnets,
> unavailable image or license versions, missing observation points,
> incorrect passive-sensor placement, policy violations, and expected
> source-to-target paths that bypass the intended control.
>
> **•** Save every reviewed design as an immutable topology revision in
> YAML or JSON. Enable Git-based review and human-readable graph diff,
> rather than storing provider commands or credentials in the canvas.

## 4.2 Canonical Topology Model

| **Entity**   | **Required Attributes**                                                                                             | **Reason**                                                                                                            |
|--------------|---------------------------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------|
| Node         | Type, role, ports, image or firmware version, placement constraints, configuration schema, health checks.           | Lets the compiler distinguish a generator, inline DUT, passive sensor, endpoint, application, database, or jump host. |
| Link         | Link type, security zone, bandwidth, addressing, routing, inspection requirement, and provider binding.             | Makes traffic-path validation possible before deployment.                                                             |
| Reservation  | Owner, tenant, time window, quota, resource locks, access grants, approval status, expiry policy.                   | Prevents conflicts around physical appliances, generator ports, licenses, and lab capacity.                           |
| Run manifest | Topology revision, test-case revision, adapters, profiles, seed, parameters, policy version, approvals, timestamps. | Provides reproducibility and a defensible evidence chain.                                                             |

## 4.3 Compiler and Lifecycle

> **1.** Validate the graph, schema, component compatibility, egress
> policy, licenses, required roles, and expected data path.
>
> **2.** Select a site based on capacity, physical ports, throughput,
> isolation tier, device availability, supported adapters, and
> maintenance windows.
>
> **3.** Allocate compute, storage, IP space, VLAN or VXLAN segments,
> VRFs, DNS entries, access routes, appliance interfaces, and generator
> ports.
>
> **4.** Generate a dependency-aware plan: reserve, create segments,
> deploy compute, configure appliances, attach access and tools, start
> telemetry, bootstrap services, and run readiness checks.
>
> **5.** Execute through a durable workflow engine with idempotency
> keys, retries, timeouts, compensating actions, and clear states from
> Draft through Archived.
>
> **6.** At expiry or closeout, stop stimuli, revoke access, collect
> evidence, detach tools, tear down workloads, release networks and
> addresses, revoke secrets, and reconcile provider state.

| **Lifecycle states** | Draft -\> Validating -\> Waiting for Approval -\> Scheduled -\> Provisioning -\> Configuring -\> Readiness Verification -\> Active -\> Expiring -\> Teardown -\> Archived. Any unsafe condition can transition to Degraded, Invalid, or Stopped without erasing evidence. |
|----------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|

## 4.4 Adapter Framework

| **Adapter Family** | **MVP Responsibilities**                                                                                  | **Later Expansion**                                                               |
|--------------------|-----------------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------|
| Compute            | Create, clone, configure, snapshot, power-cycle, and delete supported VM or container workloads.          | Bare metal, public cloud, GPU, and warm-pool lifecycle.                           |
| Network            | Create segments, routes, ACLs, NAT, port binding, and approved mirror or TAP configurations.              | Programmable fabric, cross-site placement, complex service chaining.              |
| Physical lab       | Reserve DUTs, map interfaces, validate cabling, control PDU where available, and expose health.           | Hardware discovery, remote console, automated firmware baselines.                 |
| Access             | Issue per-range VPN routes, DNS, jump-host grants, and revocation actions.                                | Device posture, JIT privileged sessions, recording, federated B2B access.         |
| Traffic and attack | Attach engines, execute manifests, enforce safety budgets, collect normalized results, stop and clean up. | Conformance SDK, partner certification, commercial generator ecosystem.           |
| Telemetry          | Configure syslog, endpoint collectors, flow export, PCAP capture, and correlation metadata.               | Normalized OCSF or ECS crosswalk, advanced analytics, and comparative dashboards. |

## 4.5 Implementation Sequence

> **1.** Define the topology domain model, state machine, policy model,
> adapter contract, and mock provider. Test plan compilation before
> touching live infrastructure.
>
> **2.** Deliver inventory, IPAM, reservation locking, audit, workflow
> durability, and one virtual compute and network provider path.
>
> **3.** Automate provision, health-check, reset, release, and
> reconciliation for one standard topology. Demonstrate cleanup after
> intentional partial failure.
>
> **4.** Add visual authoring, reusable templates, review workflow,
> quotas, and approved external API access.
>
> **5.** Integrate traffic, attack, VPN, and evidence adapters; then
> broaden component and provider coverage only after lifecycle
> reliability is measured.

# 5. Traffic and Adversary Emulation Integration

**Integration approach.** Keep network traffic generation and endpoint
adversary emulation distinct categories while coordinating both through
the scenario controller. A test case declares the desired stimulus and
evidence, not a hard-coded tool; the resolver uses capability manifests
and policy to choose the right combination.

## 5.1 Normalized Adapter Lifecycle

| **Required lifecycle** | Discover capabilities -\> Validate placement -\> Reserve or attach -\> Configure -\> Start -\> Observe -\> Pause or stop -\> Export artifacts -\> Release -\> Cleanup. Every adapter must emit health, progress, limits, errors, and cleanup receipts. |
|------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|

| **Tool or Adapter** | **Primary Role**                                                               | **Integration Plan**                                                                                                     | **Normalized Evidence**                                                               |
|---------------------|--------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------|
| TRex                | High-rate stateful or stateless packet traffic, protocol traffic, PCAP replay. | Reserve ports, map logical source and sink roles, submit STL or ASTF profiles, enforce rate and duration budgets.        | Throughput, loss, latency, flow counters, port health, profile version.               |
| Ostinato            | Protocol-aware packet crafting, precise sequences, and controlled replay.      | Deploy or reserve an agent, bind interfaces, validate stream definitions, execute bounded crafted traffic.               | Stream counters, capture references, packet profile version, errors.                  |
| Atomic Red Team     | Approved ATT&CK-aligned endpoint visibility and response validation.           | Execute vetted atomics through in-range runners; enforce OS prerequisites, cleanup, safety tier, and snapshot rule.      | Technique result, execution timestamps, cleanup state, endpoint telemetry references. |
| MITRE Caldera       | Coordinated multi-step adversary emulation inside the range.                   | Deploy controller and agents only in the isolated range; choose approved adversary profile and planner.                  | Operation status, ATT&CK mapping, agent evidence, cleanup and stop receipt.           |
| Third-party tool    | Future software, hardware, API, CLI, or replay engine.                         | Require signed capability manifest, conformance tests, scoped credentials, health API, artifact contract, and safe stop. | Version, capability record, normalized lifecycle events and artifacts.                |

## 5.2 Universal Capability Manifest

> **•** Tool type and version; supported modes, interfaces, protocols,
> capacity, locality, licenses, operating-system requirements, and
> topology attachment method.
>
> **•** Input schema for PCAP, traffic profile, crafted stream, endpoint
> action, ATT&CK technique, adversary profile, seed, rate, duration,
> source and destination roles.
>
> **•** Policy classification, required approvals, safety limits,
> privilege requirements, secret references, egress restrictions, stop
> semantics, and cleanup method.
>
> **•** Health checks, lifecycle callbacks, result schema, native
> artifact types, telemetry completeness rules, retryability, and
> structured error codes.

Run adapters as isolated workers at the site where the lab resides. The
platform supplies a reservation-bound workload manifest and short-lived
credential references; the worker never receives broad tenant
credentials, permanent device passwords, or direct access to
authoritative platform databases.

# 6. Test Case Selection and Automatic Traffic Planning


*Figure 3. The resolver converts a selected test case into an
explainable stimulus bundle.*

## 6.1 Catalog and Mapping Model

| **Record**           | **Key Fields**                                                                                                      | **Use in Planning**                                                     |
|----------------------|---------------------------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------|
| Topology revision    | Nodes, interfaces, zones, logical roles, images, configuration hashes, access policy.                               | Confirms the intended traffic path and target suitability.              |
| Test case            | Objective, variants, target control class, prerequisites, safety class, expected observations, assertions, cleanup. | The fine-grained selectable evaluation unit.                            |
| Stimulus requirement | Source and destination roles, protocol or endpoint behavior, volume, duration, required path, expected telemetry.   | Expresses what must happen independently of the tool that performs it.  |
| Binding rule         | Predicate, preferred adapters, fallback order, policy restrictions, resource and licensing constraints.             | Makes selection deterministic, explainable, and reviewable.             |
| Run manifest         | Pinned revisions, selected tools, profiles, versions, seed, limits, approvals, schedule, correlation ID.            | The immutable execution and evidence record.                            |
| Scorecard            | Ground truth, DUT observations, availability, performance, evidence completeness, validity state.                   | Prevents scoring incomplete or contaminated runs as valid pass or fail. |

## 6.2 Resolver Workflow

> **1.** The trainer selects a scenario family, individual test case and
> variant, control type, workload scale, duration, and intended
> enforcement mode.
>
> **2.** The resolver validates the topology roles and inspection path,
> then filters adapters by approved status, capability, capacity,
> placement, interface mapping, license, target OS, tenant policy, and
> safety class.
>
> **3.** The resolver composes a bundle when needed. For example: TRex
> for business-like baseline load, Ostinato for a precise network
> condition, and Atomic Red Team or Caldera for preapproved endpoint
> behavior.
>
> **4.** The user sees the selected tools, source and target roles,
> timing phases, rate ceilings, expected telemetry, rationale, fallback,
> and any approval requirement before the run begins.
>
> **5.** The controller creates a signed run manifest, performs a dry
> health check, and executes baseline, stimulus, recovery, and
> observation phases on a synchronized timeline.
>
> **6.** The score service correlates generator ground truth, DUT
> decisions, target health, endpoint activity, and collectors. It marks
> evidence as valid, invalid, partial, or failed; it never silently
> converts a missing evidence chain to a test outcome.

## 6.3 Initial Binding Rules

| **Test Need**                                                | **Preferred Engine** | **Typical Complement**                | **Selection Condition**                                                                 |
|--------------------------------------------------------------|----------------------|---------------------------------------|-----------------------------------------------------------------------------------------|
| High-rate repeatable stateful or stateless network workload  | TRex                 | Passive capture or endpoint emulation | Generator ports have the required path, capacity, and exclusive reservation.            |
| Precise packet craft, protocol variation, or replay fidelity | Ostinato             | TRex background load                  | Test requires packet-level control or replay more precisely than a general profile.     |
| Non-destructive endpoint behavior validation                 | Atomic Red Team      | TRex or Ostinato surrounding activity | A range-owned endpoint and approved behavior category are available.                    |
| Coordinated time-sequenced endpoint emulation                | MITRE Caldera        | TRex baseline traffic                 | Controller, agents, policy, isolation, and target health are validated.                 |
| Future proprietary or commercial capability                  | Universal adapter    | Any compatible approved tool          | Adapter passes conformance and exposes safe lifecycle, telemetry, and cleanup behavior. |

| **No silent fallback** | If no approved mapping satisfies a selected test case, transition to Needs Authoring. Require a new binding rule, content review, and the appropriate safety approval before execution. |
|------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|

# 7. Bake Off and Live Fire POC Design


*Figure 4. Product-neutral inline POC pattern with independent evidence
collection.*

**POC design rule.** Standardize topology and measurement points by
security-control class, then pin the topology snapshot, test-case set,
input seed, timing, tool versions, and scorecard before evaluating a
candidate. Competing enforcement products must run in separate,
identical test environments rather than in a shared chain.

| **Control Type**  | **Placement Pattern**                                                         | **Primary Measures**                                                                           | **Special Gate**                                                                   |
|-------------------|-------------------------------------------------------------------------------|------------------------------------------------------------------------------------------------|------------------------------------------------------------------------------------|
| IDS               | Passive TAP, SPAN, or virtual packet broker; never in the forwarding path.    | Detection coverage, alert latency, ground-truth correlation, false positives.                  | Mechanically validate no packet-forwarding dependency exists.                      |
| IPS               | Inline routed or transparent path between source and protected workload.      | Allow and block correctness, throughput, latency, loss, resilience, target availability.       | Agree fail-open or fail-closed behavior and test the POC-specific bypass path.     |
| Firewall or NGFW  | Inline north-south or segmented east-west policy path.                        | Policy hit accuracy, session establishment, application recognition, enforcement, logging.     | Validate business baseline traffic before any negative stimulus.                   |
| Database firewall | Proxy, inline, agent, or monitoring point between app and synthetic database. | Query-policy decisions, session logs, transaction result, database performance.                | Synthetic/sanitized data only; protect database credentials and retained evidence. |
| EDR               | Agent on designated endpoint with controller and management in POC enclave.   | Technique coverage, event quality, response latency, containment behavior, endpoint usability. | Only approved non-destructive behavior on named range-owned endpoints.             |

## POC Readiness and Scorecard

> **•** Agree scope, test cases, safety mode, time window, stop
> authority, data handling, product baseline, and evidence access before
> provisioning.
>
> **•** Run a baseline phase first: forwarding, routing, time
> synchronization, application behavior, capture quality, telemetry, and
> product log delivery must be healthy.
>
> **•** Capture detection or decision correctness,
> alert/enforcement/recovery latency, false positives, throughput, loss,
> connection and transaction success, endpoint usability, and operator
> effort.
>
> **•** Retain the topology manifest, DUT firmware and policy version,
> traffic profiles, generator counters, packet/flow evidence where
> allowed, target health, native events, scorecard, and cleanup result.
>
> **•** Use just-in-time vendor management access in a separate
> management boundary. Vendor users must not receive generator,
> cross-tenant, control-plane, or unapproved target access.

# 8. Secure Access and Connectivity

**Access approach.** Use WireGuard as the preferred operational default
for user VPN because of its simplicity and performance, while retaining
OpenVPN compatibility where client or policy constraints require it.
Both options must be integrated through a common access adapter that
issues individual, time-bound configurations and range-specific routes.

## 8.1 User and Training Access

> **•** Authenticate through enterprise SSO and MFA where available.
> Otherwise issue unique temporary credentials with defined expiry and
> revocation procedures; never use shared VPN accounts.
>
> **•** Use role and attribute checks for trainee, trainer, evaluator,
> vendor operator, range operator, tenant administrator, and auditor.
> Grant routes based on reservation, tenant, project, site, and duration
> rather than role alone.
>
> **•** Route trainees only to their assigned jump host or lab segment.
> Block access to the management plane, other tenants, external POC
> networks, and unrestricted Internet egress.
>
> **•** Record login, MFA, VPN session, route assignment, privileged
> action, access-policy violation, revocation, and emergency disconnect
> events under the run or reservation correlation ID.

## 8.2 Site to Site POC Access

> **•** Create a temporary per-POC routed Layer 3 tunnel to a dedicated
> customer or partner test enclave. Do not bridge an uncontrolled Layer
> 2 domain across sites.
>
> **•** Require named prefixes, ports or protocols, bandwidth and rate
> limits, DNS behavior, MTU testing, ownership, maintenance window,
> expiry, and stop authority in the approved route matrix.
>
> **•** Use mutual authentication, tenant VRFs, explicit route filters,
> source-address validation, ACLs, egress controls, and NAT or proxy
> design when address space overlaps.
>
> **•** Withdraw routes before credentials at closeout, remove tunnel
> keys/certificates and firewall rules, verify no remote path remains,
> and retain a signed teardown record.

# 9. Shared Run Lifecycle and Evidence Model

| **Run lifecycle** | Draft -\> Approved -\> Planned -\> Provisioning -\> Ready -\> Executing -\> Collecting -\> Scoring -\> Cleaning -\> Closed. A run can become Degraded, Invalid, or Stopped at any time; this preserves diagnostics and evidence while halting unsafe activity. |
|-------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|

## Evidence Package

| **Artifact**                      | **Minimum Contents**                                                                                                                      | **Retention and Integrity**                                                 |
|-----------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------|
| Run manifest                      | Topology and test-case revisions, inputs, adapter and tool versions, selected profiles, policy, approvals, parameters, seed, time window. | Immutable identifier, signature or checksum, tenant-scoped retention class. |
| Lifecycle audit                   | User and service actions, policy decisions, reservations, workflow states, retries, access grants, emergency stops, cleanup receipts.     | Append-only event trail; exportable to the organization audit platform.     |
| Traffic and endpoint ground truth | Generator counters, stream or profile references, execution outcomes, endpoint action records, timing.                                    | Hash source artifacts; redact or restrict sensitive payloads.               |
| DUT and target evidence           | Alerts, policy decisions, session records, target health, application or transaction outcomes, performance metrics.                       | Preserve native form alongside normalized mapping where practical.          |
| Scorecard and report              | Validity qualification, expected vs observed results, performance, false positives, limitations, comparison notes, closeout.              | Reviewer-controlled release and versioned report history.                   |

## Reliability and Safety Behaviors

| **Scenario**                                    | **Expected Behavior**                                                                                               | **Reasoning**                                                           |
|-------------------------------------------------|---------------------------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------|
| Duplicate reservation or run request            | Return the existing idempotent operation and its state; do not allocate a second resource set.                      | Avoids double spend, duplicate traffic, and ambiguous evidence.         |
| Provider or adapter timeout                     | Stop at a safe state, retry only within budget, execute approved compensation, and surface a clear operator action. | Prevents unmanaged partial infrastructure and preserves accountability. |
| Generator, emulation, or traffic-path violation | Emergency stop the affected stimulus; revoke runner identity and isolate source segment while retaining evidence.   | Stops unsafe activity before cleanup masks the event.                   |
| Telemetry loss or significant clock drift       | Pause or mark phase invalid; do not score it as pass/fail until evidence qualification is restored.                 | Makes results defensible and comparable.                                |
| Configuration changes during a run              | Pin the existing manifest as authoritative and block or flag out-of-band drift.                                     | Protects reproducibility and bake-off fairness.                         |

# 10. Use Case Topologies and Data Flows

Every scenario below uses the same common boundary: the control path
coordinates policy and adapters; the exercise path carries only
designated user or test traffic; the evidence path receives out-of-band
records. The diagrams show the primary flow; the ordered steps specify
checks, observability, and cleanup behavior.

## 10.1 Scenario 1 Drag and Drop Topology Authoring and Provisioning


*Figure 5. Topology authoring and provisioning data flow.*

**Purpose.** Let an authorized author compose infrastructure, network,
appliance, traffic, and observability components graphically while the
platform converts the approved topology revision into a repeatable
deployment.

### Data Flow

> **1.** The author places approved catalog components on the canvas,
> connects typed interfaces, assigns zones and roles, selects safe
> variables, and submits the logical graph.
>
> **2.** The topology service validates graph semantics, image and
> license approvals, address overlap, quotas, egress policy, required
> sensor or inspection placement, and source-to-target reachability.
>
> **3.** The reviewer sees the topology diff, resource impact, exposure,
> policy exceptions, and intended flow. An approved revision becomes
> immutable.
>
> **4.** The compiler resolves site placement, physical or virtual
> resources, segments, IPAM, DNS, ACLs, access routes, port bindings,
> and dependency order; it writes an execution plan and idempotency
> keys.
>
> **5.** Adapters provision compute and networking, configure
> appliances, attach tools and collectors, bootstrap workloads, and
> return resource receipts and health results.
>
> **6.** The readiness gate checks service paths, collector
> reachability, time synchronization, expected deny paths, and access
> restriction. The system marks the range Ready and records a reset
> checkpoint when allowed.
>
> **7.** On change or expiry, the workflow uses reverse dependency
> order: stop runs, withdraw access, preserve evidence, detach tools,
> remove workloads and network attachments, release IPs and secrets, and
> reconcile remaining provider state.

**Evidence and acceptance.** Retain the authored graph, revision,
review, compiled plan, provider inventory, connectivity matrix,
image/configuration/adapter versions, health checks, and cleanup
receipts. A failed provisioning must either roll back safely or list
explicit operator actions; it must never leave silent unmanaged
resources.

## 10.2 Scenario 2 Remote Trainee and Trainer Access


*Figure 6. Remote access topology for trainees and trainers.*

**Purpose.** Give trainees controlled access to an allocated lab while
trainers observe readiness and permitted learning signals without
exposing platform management interfaces.

### Data Flow

> **1.** The trainer selects a cohort, approved topology revision,
> test-case set, access window, and per-user or per-team isolation mode.
>
> **2.** The orchestrator provisions the range, allocates addresses,
> configures ACLs and routes, starts the required workloads and sensors,
> and records the ready-state checkpoint.
>
> **3.** After SSO and MFA, the access adapter creates a short-lived
> WireGuard or OpenVPN configuration linked to the trainee identity,
> lab, route policy, and expiry.
>
> **4.** The trainee receives only the assigned jump-host or lab routes.
> Exercise traffic remains within the designated lab and DUT path; no
> management, cross-tenant, or broad egress route is provided.
>
> **5.** Collectors receive endpoint, network, application, and DUT
> telemetry out of band. Trainers use the portal to review readiness,
> permitted progress signals, and intervention controls.
>
> **6.** At session end or expiry, the system revokes VPN access before
> releasing the address range, stops stimuli, saves policy-approved
> artifacts, restores or tears down the lab, and returns capacity.

**Safeguards.** Enforce route allowlists, source-address validation,
bandwidth limits, short credential lifetime, audit logging, and an
emergency control that disconnects users and quarantines a lab without
deleting diagnostic evidence. A failed readiness check leaves the lab
inaccessible until it is rebuilt or restored.

## 10.3 Scenario 3 Fine Grained Test Case Selection and Stimulus Resolution


*Figure 7. Test-case selection and stimulus-resolution data flow.*

**Purpose.** Allow a trainer or evaluator to choose a test at a
meaningful level of detail and have the platform select the safest
compatible traffic and endpoint-behavior bundle automatically.

### Data Flow

> **1.** The user selects scenario family, test case, variant, target
> control class, workload scale, duration, and observation-only or
> enforcement-validation mode.
>
> **2.** The resolver reads machine-readable requirements: topology
> roles, protocol or behavior needs, required path, volume, timing,
> expected telemetry, success assertions, safety tier, and cleanup
> rules.
>
> **3.** The resolver confirms topology compatibility and filters tools
> using capability manifests, port or host placement, capacity, license,
> version, OS prerequisites, isolation, and policy.
>
> **4.** It composes a stimulus bundle such as TRex baseline traffic
> plus an Ostinato packet variation and an Atomic Red Team endpoint
> action, or Caldera for an approved multi-step endpoint profile.
>
> **5.** The platform presents the plan, selected engines, reasoning,
> fallback, timing phases, rate caps, endpoints, evidence sources, and
> approval requirement. An authorized user may choose a compatible
> override.
>
> **6.** The run controller performs a dry health check, launches
> baseline, stimulus, recovery, and cooldown phases, and shares a
> correlation ID across tools, DUTs, targets, and collectors.
>
> **7.** The scorecard correlates ground truth with observed results,
> captures completeness and timing, and reports valid, invalid, partial,
> or failed status. Cleanup stops adapters, revokes run identity, saves
> evidence, and resets the range as required.

**Safeguards.** No automatic fallback to an unapproved engine; a missing
mapping becomes a controlled authoring task. Atomic Red Team and Caldera
operate only against designated range-owned endpoints with no
uncontrolled external route. If path validation, telemetry, target
health, or time synchronization fails, stop the phase and invalidate the
result until reviewed.

## 10.4 Scenario 4 Security Product Bake Off and Live Fire POC


*Figure 8. Bake-off and live-fire POC topology and evidence path.*

**Purpose.** Evaluate IPS, IDS, firewall, NGFW, database firewall, or
EDR products against reproducible workloads and controlled behavior
simulations without relying on production assets.

### Data Flow

> **1.** The POC sponsor and evaluator approve a charter that defines
> product baseline, topology mode, scope, permitted test cases,
> scorecard, data handling, duration, safety mode, and stop authority.
>
> **2.** The orchestrator deploys the isolated POC environment, reserves
> exclusive ports, attaches the DUT, sources, target workloads,
> collectors, and tool adapters, and grants limited vendor management
> access in a separate zone.
>
> **3.** A baseline phase verifies routing, forwarding, time
> synchronization, application or database behavior, packet or flow
> capture, product log delivery, and clean policy state.
>
> **4.** The test resolver pins the topology, traffic or behavior
> profiles, seeds, tools, timing, and case versions. Each candidate gets
> the same manifest in a separate range run.
>
> **5.** Controlled traffic traverses the approved inspection or
> enforcement path. For EDR, approved actions occur only on named target
> endpoints in the POC enclave.
>
> **6.** Independent collectors correlate generator ground truth, DUT
> logs and policy decisions, target service health, endpoint or database
> results, performance, and product configuration state.
>
> **7.** The score engine qualifies evidence, calculates measures,
> exports the evidence package, revokes vendor access, restores the DUT
> and targets, removes temporary secrets or licenses according to
> agreement, and releases the range.

**Safeguards.** Start passive or observe-only when practical, then
enable inline enforcement only after an explicit gate. Test and agree
POC-specific bypass behavior; never assume a generic fail-open design is
safe. Stop immediately if traffic crosses an unapproved boundary, target
health breaches its agreed threshold, evidence collection fails, or
product configuration drifts.

## 10.5 Scenario 5 Site to Site VPN for a Live Fire POC


*Figure 9. Site-to-site POC connectivity topology and data path.*

**Purpose.** Extend a controlled POC from a customer or partner
designated test enclave into the range without letting the site-to-site
connection become broad production network access.

### Data Flow

> **1.** The two network teams agree a route matrix with exact source
> and destination prefixes, permitted protocols, bandwidth, rate limits,
> DNS, MTU, NAT needs, ownership, expiry, and emergency stop authority.
>
> **2.** The platform creates a per-POC tenant VRF and models the remote
> test enclave as an external topology node. Policy rejects default
> routes, broad advertisements, general production ranges, and
> cross-tenant exposure.
>
> **3.** The teams exchange short-lived public keys or certificates,
> configure the WireGuard or OpenVPN tunnel, and validate tunnel health,
> route selectors, source-address validation, MTU behavior, and firewall
> policy before tests begin.
>
> **4.** The orchestrator proves that the remote source reaches only the
> approved POC ingress and that no management or unrelated tenant route
> exists.
>
> **5.** Approved POC traffic crosses the encrypted tunnel, enters the
> tenant VRF, traverses the intended DUT or sensor path, and reaches
> only protected range workloads. Evidence collection remains out of
> band.
>
> **6.** At completion or expiry, the platform stops tests, withdraws
> routes before revoking tunnel credentials, captures final tunnel and
> DUT evidence, removes keys and rules, and confirms closure.

**Safeguards.** Fail closed by default. If overlapping address space,
unexpected route advertisement, or out-of-scope traffic is detected,
withdraw routes and pause the run before investigation. Any
availability-oriented bypass behavior needs separate written approval
and demonstration inside the POC enclave.

# 11. Security Governance and Safety Controls

| **Control Area**         | **Required Control**                                                                                                                                          | **Verification**                                                                       |
|--------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------------------|
| Isolation                | Separate management, control, lab data, access, evidence, and external POC zones. Use VRFs, VLANs or VXLANs, ACLs, security groups, and default-deny routing. | Connectivity matrix and periodic isolation tests prove allowed and prohibited paths.   |
| Identity and access      | SSO or temporary unique identities, MFA where available, tenant-aware RBAC plus attributes, short-lived VPN and adapter credentials, JIT vendor access.       | Audit shows identity, policy basis, access window, routes, and revocation.             |
| Scenario safety          | Approval state, target ownership, safety class, time/rate bounds, controlled egress, designated stop authority, and emergency control.                        | Run manifest and policy gate captured before execution; stop drill proves enforcement. |
| Secrets and supply chain | Central secrets manager, scoped references, signed images and adapters, SBOM, dependency and secret scanning, license inventory.                              | Release evidence and image or adapter provenance reviewed before promotion.            |
| Evidence and data        | Encrypt in transit and at rest, tenant segregation, retention classification, checksums, export controls, and secure disposal.                                | Artifact inventory supports chain of custody and closeout review.                      |
| Change and drift         | Versioned topology, test content, product configuration, access policy, and adapter release; detect unapproved mutation.                                      | Diff, approvals, run manifest, and reconciliation report remain linked.                |

## Safety Classification

| **Class**             | **Examples**                                                                                          | **Approval and Execution Rule**                                                                         |
|-----------------------|-------------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------|
| Standard training     | Prebuilt trainee labs, normal traffic, approved endpoint observations.                                | Template owner approval; automated execution in isolated range with normal rate limits.                 |
| Controlled validation | Crafted packets, approved atomic test, POC baseline, inline enforcement test.                         | Test owner and range policy approval; named target and bounded duration.                                |
| Live fire POC         | External test enclave, high-rate traffic, vendor-managed DUT, multi-step controlled emulation.        | POC charter, security/network approval, route matrix, named stop authority, active operator visibility. |
| Prohibited            | Production targeting, arbitrary external scanning, destructive actions, uncontrolled Internet egress. | Rejected by policy; require a separate authorized program outside this platform scope.                  |

# 12. Operational Readiness and Service Model

## Operational Roles

| **Role**                        | **Primary Accountability**                                                                        | **Key Handover Artifact**                                     |
|---------------------------------|---------------------------------------------------------------------------------------------------|---------------------------------------------------------------|
| Service owner                   | Service catalogue, roadmap, demand priorities, stakeholder communications, and funding direction. | Approved roadmap and monthly service report.                  |
| Platform and SRE team           | Control plane, site agents, releases, reliability, telemetry, backup, and recovery.               | Runbooks, dashboards, release records, DR evidence.           |
| Range engineering               | Topology templates, images, resource pools, DUT compatibility, and lab quality.                   | Versioned blueprints, image catalog, capacity registry.       |
| Traffic and content engineering | Test cases, profiles, adapters, safety classification, evidence and scoring.                      | Catalog, binding rules, conformance results, content reviews. |
| Network and security operations | Segmentation, VPN, site-to-site connectivity, access, vulnerability and incident response.        | Route matrices, change records, emergency procedures.         |
| POC lead and trainers           | Engagement objectives, cohorts, scorecards, event control, user support, and closeout.            | POC charter, training guide, scorecard, lessons learned.      |

## Pilot Service Targets

| **Signal**                             | **Pilot Target or Alert**                                                                        | **Owner**                       | **Launch Gate**  |
|----------------------------------------|--------------------------------------------------------------------------------------------------|---------------------------------|------------------|
| Control plane and VPN availability     | 99.5 percent during published service hours; page on prolonged unavailability.                   | Platform and network operations | Required         |
| Standard topology provisioning         | Measure median and p95 from accepted request to ready range; investigate failed cleanup.         | Platform and range engineering  | Required         |
| Run validity and evidence completeness | All results carry validity status; investigate any missing required evidence source.             | Traffic/content engineering     | Required         |
| Orphaned resource rate                 | No unresolved resource after successful teardown; daily reconciliation alert on any orphan.      | Platform and range engineering  | Required         |
| VPN access policy violations           | Alert immediately on prohibited route or identity behavior; session revocation available.        | Network/security operations     | Required         |
| Emergency stop performance             | Demonstrate safe stop of stimuli, user access, and temporary POC tunnel within agreed objective. | Range and security operations   | Required for POC |

## Standard Runbooks

> **•** Daily health check for control plane, site agents, VPN, capacity
> pools, expiring credentials, adapters, time synchronization, collector
> reachability, and orphaned resources.
>
> **•** Pre-event readiness: scope, approvals, topology and product
> baseline, traffic limits, target health, evidence path, bypass and
> stop control, operator contacts.
>
> **•** Emergency response: stop stimuli, isolate sources, revoke access
> or routes, preserve evidence, assess boundary, communicate, and
> restore only under change control.
>
> **•** Closeout: capture evidence, score, preserve or sanitize
> artifacts per policy, reset or teardown, revoke access, remove
> temporary POC connectivity, reconcile, and document lessons learned.

# 13. Delivery Roadmap and Acceptance Gates

**Indicative delivery plan.** A focused 24 to 28 week pilot is realistic
for a dedicated cross-functional team after infrastructure selection and
procurement. Security, operations, documentation, testing, and content
governance are continuous workstreams, not a late hardening stage.

| **Phase**                     | **Indicative Timing** | **Primary Outcome**                                                                                | **Exit Criteria**                                                                                           |
|-------------------------------|-----------------------|----------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------|
| 0 Mobilize and discover       | Weeks 1 to 3          | Use cases, site inventory, isolation and identity decisions, architecture, backlog, risk register. | Signed scope, target architecture, adapter contract, initial template and POC priorities.                   |
| 1 Secure foundation           | Weeks 4 to 7          | Segmented hosting, identity, CI/CD, secrets, telemetry, image pipeline, VPN proof of concept.      | One user reaches an isolated test network through approved VPN; no uncontrolled route exists.               |
| 2 Orchestrator MVP            | Weeks 6 to 13         | Topology model, catalog, reservation, workflow, one compute/network path, reset/release/audit.     | One template provisions, validates, resets, and fully cleans up without manual infrastructure intervention. |
| 3 Traffic and test automation | Weeks 10 to 16        | Traffic intent, native adapters, catalog, resolver, safety controls, evidence collection.          | Chosen test case resolves a compatible traffic/behavior plan and produces qualifying evidence.              |
| 4 POC readiness               | Weeks 14 to 20        | Inline/passive/EDR/database patterns, scorecards, vendor access, site-to-site workflow.            | One controlled security-product POC completes from baseline through teardown.                               |
| 5 Harden and pilot            | Weeks 20 to 24        | Performance, security validation, runbooks, training, pilot exercises, remediation.                | Representative user groups complete target workflows; critical issues closed or formally accepted.          |
| 6 Industrialize               | Week 25 onward        | Additional providers and content, broader POC coverage, HA, scale and cost controls.               | Release roadmap approved based on measured pilot outcomes.                                                  |

## MVP Definition

> **•** One primary location and infrastructure substrate; three
> approved topology templates; a limited, curated component catalog.
>
> **•** Visual design, topology manifest, validation, reservations,
> quotas, provisioning, health checks, reset, teardown, audit, and
> reconciliation.
>
> **•** Native basic lifecycle integration for TRex, Ostinato, Atomic
> Red Team, and MITRE Caldera, backed by a universal adapter contract.
>
> **•** Ten to twenty curated test cases, deterministic resolver rules,
> one chosen inline IPS or NGFW POC blueprint, role-restricted user VPN,
> and one controlled site-to-site POC workflow.
>
> **•** Central logs, evidence packages, basic report and dashboard,
> safety policy, operational runbooks, and support handoff.

## Acceptance Gates

| **Capability**             | **Acceptance Evidence**                                                                                                                                                   |
|----------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| Foundation                 | Documented zones enforced by deny-by-default policy; identity, MFA, secrets, logging, scan, backup, monitoring, and time sync are demonstrated.                           |
| Orchestrator               | Authorized user creates or selects a permitted template, sees validation, receives workflow state, and observes safe rollback or explicit recovery after fault injection. |
| Traffic and test selection | Selected test deterministically explains tool choice, validates prerequisites and limits, records ground truth, and supports emergency stop plus evidence export.         |
| POC                        | DUT placement, management/data separation, bypass or rollback, scorecard, version pinning, and reproducible evidence package are demonstrated.                            |
| Access                     | Individual users receive role-appropriate, expiring routes; trainees cannot reach other tenants, control plane, or unapproved management networks.                        |
| Pilot exit                 | Two representative user groups complete request-to-teardown workflow; high-risk defects are remediated or accepted; operations use runbooks successfully.                 |

# 14. Risks Decisions and Next Steps

## Principal Risks and Mitigations

| **Risk**                                                    | **Mitigation**                                                                                                                                          |
|-------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------|
| Scope expands toward a full commercial orchestration suite. | Fix the MVP boundary, use a narrow component catalog, prioritize the five core scenarios, and maintain a governed release roadmap.                      |
| Traffic or emulation crosses the intended boundary.         | Use segmented zones, default-deny egress, route validation, traffic budgets, continuous telemetry, approvals, and an operator-visible emergency stop.   |
| Tool adapters behave inconsistently.                        | Enforce a common lifecycle and conformance suite; reject integrations without cleanup, health, telemetry, safety limits, and structured error behavior. |
| Capacity cannot support realistic POCs.                     | Benchmark representative topology and traffic classes early; model exclusive ports, DUTs, licenses, and operator needs before committing POC scope.     |
| POC evidence is incomplete or incomparable.                 | Pin versions, timing, seeds, topology, product configuration, data sources, and scoring logic. Mark incomplete evidence invalid rather than conclusive. |
| Site-to-site connectivity becomes broad network access.     | Temporary per-POC tunnels, dedicated VRFs, exact selectors, route filters, NAT for overlap, expiry, monitoring, and signed teardown.                    |
| Operational load outgrows team capacity.                    | Automate validation, cleanup, image lifecycle, health checks, and reporting; publish service hours and set supported workload boundaries.               |

## Open Decisions to Close by End of Discovery

> **•** Confirm primary hosting model and target site; select the first
> supported compute and network providers and physical appliance pool.
>
> **•** Confirm tenant isolation tier, data classifications, retention,
> legal/safety controls, and the approval authority for live-fire POCs.
>
> **•** Choose the first security-control category and partner or
> customer POC cohort; validate licenses, product APIs, and required
> test content.
>
> **•** Confirm identity, MFA, secrets, VPN, PKI, SIEM, object storage,
> DNS/IPAM, and existing network automation standards.
>
> **•** Set pilot capacity, target concurrency, service hours, staffing,
> cost model, acceptance measures, and recovery objective.

## Recommended Next Steps

> **1.** Approve this reference design as the discovery baseline and
> appoint a service owner plus architecture, security, network,
> platform, content, and POC workstream leads.
>
> **2.** Run a two-to-three week discovery to close the hosting,
> isolation, identity, inventory, capacity, licensing, and pilot-P0C
> decisions.
>
> **3.** Create an architecture decision record for the canonical
> topology schema, adapter contract, policy model, and first-site
> execution architecture.
>
> **4.** Build a mock-provider proof of concept to validate plan
> compilation, lifecycle idempotency, rollback, and manifest evidence
> before connecting production infrastructure.
>
> **5.** Prioritize a single inline IPS or NGFW POC and a remote
> training lab as the end-to-end pilot journeys; use their results to
> sequence the remaining adapters and templates.

## First 30 Days of the Pilot

| **Timebox**   | **Committed Outcome**                                                                                                                                     |
|---------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------|
| Days 1 to 5   | Name accountable workstream leads; approve the safety baseline, pilot scope, decision log, and emergency-stop authority.                                  |
| Days 6 to 15  | Complete the site, identity, network, device, traffic-tool, capacity, and evidence-path inventory; publish the first target architecture decision record. |
| Days 16 to 25 | Exercise a mock-provider topology through validation, reservation, provisioning, rollback, VPN access, telemetry, and cleanup evidence.                   |
| Days 26 to 30 | Select the initial IPS or NGFW POC and remote-training blueprint; approve its charter, scorecard, route matrix, test content, and readiness runbook.      |

This plan provides a controlled route from a focused pilot to a scalable
cyber range service. The core success measure is not the number of
components that can be placed on a canvas; it is whether authorized
teams can safely reproduce a meaningful lab or POC, select the right
stimulus, capture trustworthy evidence, and return the environment to a
known clean state.
