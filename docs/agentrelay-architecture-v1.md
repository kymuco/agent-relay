# AgentRelay Architecture v1 — Federated Agency Runtime

Status: proposed architecture and source audit; not a claim of implemented behavior.
Baseline: `1fa11d21765ec37718d34123e41d80cafca52662` (NA-08.8.2).
Scope: local continuity, bounded individual agency, interoperable collaboration.
No new authority, external protocol version, database migration or executable behavior is introduced by this document.

## 1. Product boundary

AgentRelay connects independently owned orchestrators. Each participant controls its
own cognition, private state, tools, worker delegation, budgets and grants.
A shared project is not a global controller. A mission can have a temporary
coordinator or integration owner; there is no permanent master agent.
Same-code profiles (Ragna and Silver Wolf) are a useful test, not proof of
heterogeneous interoperability (Yuki remains an independent implementation).

Three product properties:
- Continuity: survive conversation changes and recover durable state after restart.
- Agency: choose useful actions toward authorized objectives, not execute arbitrary
  model output.
- Federation: make, accept, fulfill, reject and revise explicit inter-agent
  commitments while preserving local authority.

Non-goals for the current horizon: artificial consciousness, unlimited autonomy,
global consensus over all agent state, unrestricted tool delegation, a new
distributed database, replacing Codexia/Runplane, a general-purpose workflow
language, or treating Telegram/GitHub as the agent kernel.

## 2. Authority and conceptual vocabulary

These are semantic boundaries, not a requirement to introduce seven classes or
replace the existing stores.

| Concept | Meaning | Current anchor |
| --- | --- | --- |
| Identity | Local agent, owner, authenticated peer and namespace | agent_profile, collaboration_github |
| Objective | Desired outcome and acceptance criteria | mission_state, immutable shared manifest |
| Grant | Local allowed effects, scope, budget, expiry, stop generation | MissionPolicy, agent_control, admission |
| Intention | Chosen next direction or plan | mission cognition, shared plan |
| Commitment | Accepted obligation between named agents | collaboration_protocol/state/tasks |
| Activity | Reserved/started/returned operation with correlation | mission dispatch ledger, dialogue turns, integration ops |
| Evidence | Observed facts, exact source identities and qualified assessments | mission evidence, integration and shared completion |

Peer requests, message contents, model outputs, repository text and evidence are
data, never grants. Remote acceptance cannot expand local permissions. Local
revocation prevents new reservations; an already-started external request may
still complete and must be reconciled, not described as forcibly rolled back.

## 3. Source audit

The following are source observations, not a security proof or live acceptance.

| Component | Preserve | Gap / risk to investigate |
| --- | --- | --- |
| agent_profile.py, agent_control.py | Local namespaces and stop-generation admission | Identity mapping is not complete credential/sandbox isolation |
| mission_state.py, mission_ledger.py | Durable mission grant, typed origins and observable task ledger | Multiple phase-specific transitions; no unified readiness/wait projection |
| mission_semantic_repair.py and evidence modules | Bounded repair and fresh exact-SHA evidence | Live semantic correctness and recovery coverage remain separate claims |
| collaboration_state.py, collaboration_github.py | Transactional outbox, deduplication, authenticated account mapping, no blind POST replay | First unresolved outgoing event can hold up later events (see A1) |
| collaboration_cognition.py, collaboration_negotiation_recovery.py | Bounded isolated cognition, deterministic admission and repair snapshots | A consumed trigger or exhausted repair can leave the peer waiting (A2) |
| collaboration_shared.py, collaboration_tasks.py | Immutable manifest, exact two-task negotiation, disjoint paths, typed origins | Current two-agent GitHub-specific topology is a pilot, not general federation |
| collaboration_integration.py, collaboration_revision.py | Exact-SHA reviews, isolated integration and bounded revisions | Status and retry behavior are phase-specific; some blocked conditions remain ambiguous |
| collaboration_completion.py | Both matching approvals and exact checkpoint; no default-branch merge authority | Negative votes mark completion blocked without closing the dialogue |
| agent_relay.py | One local Host connects existing subsystems | Serial collaboration exchange mixes I/O, cognition and phase progression (A3) |

A1 — Head-of-line blocking (source-derived):
`CollaborationStore.pending()` selects one first unsent applied event.
`sync_github()` reconciles that event or attempts its POST once. A reserved
attempt that cannot be observed remotely remains unsent; the next tick selects
it again. This intentionally prevents blind replay, but also potentially
starves independent later events. Do not fix by retrying every POST or skipping
causal prerequisites. Model explicit uncertain delivery, preserve ordering of
dependent events, allow only independently safe lanes to progress, provide a
bounded reconciliation/operator path.

A2 — Lifecycle ambiguity (source-derived):
`negotiation_recovery.finish()` can mark a repair chain blocked without changing
the dialogue state. `collaboration_shared.busy()` blocks new same-peer/thread
sessions in active or exhausted state until the deadline. `complete()` closes
the dialogue after two approvals but not after a negative vote. The earlier
format_failed incident is a live example of stalled negotiation; these other
paths are source-derived risks, not independently reproduced live failures.
Do not automatically free the lock while outstanding effects or obligations
remain unresolved. Distinguish terminal, waiting and reconciliation-required.

A3 — Scheduling coupling (source-derived):
`AgentRelay._tick_collaboration()` runs transport synchronization, admission,
native bridge, one dialogue invocation, integration and completion within a
managed exchange thread; a new exchange is skipped while it is alive.
Slow or stalled operations can delay other collaboration progress. Establish
observable deadlines and deterministic readiness before splitting execution
lanes. No network I/O under the short stop-generation reservation lock.

A4 — Semantic limits:
`validate_manifest()` is exactly two distinct participants and a GitHub
repository/thread. `validate_plan()` is exactly two tasks. These constraints
are correct for the existing test envelope; do not silently generalize the
current wire format or rewrite accepted manifests.

A5 — Recovery scope:
NA-08.8.2 retries known rejected negotiation decisions at most twice per
root observation, consuming existing turn budget. It does not guarantee a
formal plan after successful prose, handle arbitrary peer silence, or replay
historical failures without snapshots. A claimed repair interrupted by
restart is not automatically replayed. Current blocked diagnostics are local,
not a bilateral termination protocol.

## 4. Target local lifecycle contract

Use a read-only projection over existing durable records before changing
any state transition. Do not confuse dialogue state, mission status, task
status, delivery status and aggregate project status.

Every admitted nonterminal activity must expose at least one of:
- READY: a locally eligible next reservation (not permission to bypass policy).
- RUNNING: exact operation/attempt identity, start and bounded observation.
- WAITING: named dependency or expected event, responsible party, wake condition,
  and deadline / next check.
- RECOVERING: reason, original observation identity, attempt budget and next check.
- RECONCILIATION_REQUIRED: an external effect might have happened; no blind replay.
- BLOCKED: reason, evidence, whether there are any outstanding obligations,
  and an authorized recovery or escalation route if one exists.

Terminal outcomes distinguish COMPLETED (evidence and criteria), FAILED,
EXPIRED, CANCELLED and REVOKED. Terminal local status does not prove the peer
has observed it or that an in-flight effect was undone. If evidence is missing,
show UNKNOWN, never invent success or failure.

Suggested projection fields: schema, objective_id, local_actor, phase, state,
reason_code, last_transition_at, activity_id, wait_for, next_check_at, deadline,
budget_remaining (per resource), outstanding_effects, allowed_recovery,
evidence_refs. Exact names and state mapping are to be validated in Simulation
Lab; this is not yet a wire schema.

Progress means a durable transition that advances an objective or resolves
a dependency, not a poll, heartbeat or model token count. A bounded timer may
request reevaluation but must not manufacture peer authority or renew a grant.

## 5. Decision and effect invariants

1. Every new effect is admitted against current owner, generation, scope,
   deadline and resource limits at the reservation boundary.
2. Each logical operation has a stable correlation and a durable attempt record.
   Repeated delivery must not reserve the same logical effect twice.
3. Unknown outcomes are reconciled using independent observations; retries
   require an explicit safe policy and cannot assume the effect did not happen.
4. Each model call, including correction and reevaluation, counts against its
   grant. A new observation does not replenish the parent budget.
5. Accepted manifests and plans are immutable. Revised intentions must use a
   distinct version/identity, preserve fulfilled obligations and receive
   necessary local and peer acceptance. Scope expansion requires new authority.
6. Exact-SHA source evidence, test observations, model assessments and
   authenticated review decisions are distinct evidence categories. A review
   decision is not proof of its reasoning. No completion on missing criteria.
7. No implicit default-branch merge, no credential sharing and no private
   memory export through federation.
8. Conditional liveness: if required services and participants respond, budgets
   remain and a valid action is available, the scheduler eventually considers
   it. Otherwise expose a bounded wait, block or terminal outcome. No claim of
   guaranteed success under arbitrary failure or permanent partition.

## 6. Simulation Lab (NA-08.9)

Build an offline deterministic two-node harness using real CollaborationStore,
DialogueStore, protocol validation, task admission and outbox synchronization
where possible. Use separate databases, injected clocks, scripted cognition,
in-memory fake transport/Git and recording workers. No live credentials,
network, sleeps, real GitHub mutations or real model calls. The harness may
coordinate simulated ticks; production agents remain independent.

First slice (NA-08.9.1): negotiation and delivery only. Do not simulate all of
NA-07 or invent successful integration. Start from existing test fixtures,
exercise the actual production transitions, and emit an ordered, redacted
trace with node, virtual time, observation, reservation, outcome, correlation,
budget and evidence identity. Make known gaps explicit characterization tests;
do not report them as fixed.

| Scenario | Required observation |
| --- | --- |
| N01 successful propose/accept | Both stores agree on exact plan; launch reservation once each |
| N02 invalid decision then valid | Fresh repair, original context, same authority, charged budget |
| N03 repeated invalid / actionable ignore | Bounded attempts; explicit blocked recovery |
| N04 restart before/after repair claim | Pending persists; interrupted attempt not blindly replayed |
| N05 duplicate event / wrong recipient / tampered digest | No duplicate reservation or unauthorized admission |
| N06 stop or expiry between claim and response | No new admitted effect; in-flight outcome separately observed |
| N07 wrong plan SHA / out-of-scope path | Reject; no native launch |
| N08 both wait / peer unavailable | Characterize current stall; target wait reason + bounded next check |
| N09 ambiguous POST with later independent event | Characterize current queue blocking; no duplicate POST |
| N10 transport delivered but ACK lost | Reconcile same event; no repeated effect |
| N11 restart after native launch reservation | Reconcile by exact typed origin; never invent launch |
| N12 accepted plan, stale repair snapshot | No repeated proposal or execution |

Second slice: exercise exact-SHA task results, peer revision, semantic repair,
integration, both goal votes and completion using real phase boundaries and
controlled fixtures. Inject task failure, negative review, unavailable model,
mismatched checkpoint, external effect ambiguity and stop. Do not treat mocked
worker success as verification of generated software.

Third slice: live acceptance after deterministic tests. Use at least one
ordinary successful scenario and deliberate recoverable failures, with recorded
trace, exact commit, budgets, independent verification and no manual phase
advancement. Include a Windows run because that is the real deployment
environment. Compare with single-agent baseline on task success, human
interventions, wall time, model calls and evidence quality under comparable
resource envelopes. Report negative outcomes, not just favorable examples.

## 7. Development sequence and gates

- NA-08.8.2: Linux CI passed on the audited baseline; both Windows jobs were
  cancelled, not failed or passed. Live recovery remains unverified.
- NA-08.9.1: add the offline negotiation/delivery simulation and characterize
  N01–N12; report which cases are implemented and which remain known gaps.
- NA-08.9.2+: targeted fixes driven by reproducible scenarios, especially
  waiting/uncertain delivery and terminal session ownership. Keep no-blind-replay
  and explicit authority invariants.
- NA-08.10: read-only common lifecycle projection first, then justified
  transition changes. Avoid a new universal scheduler until needed.
- NA-08.11: joint live acceptance including a faulted mission and independent
  goal assessment; collect both nodes' evidence.
- FED-01: minimal versioned interoperability specification with Yuki's actual
  capabilities and constraints; language-neutral fixtures before generalization.
  Can begin design in parallel with reliability work; do not claim compatibility
  until a different implementation passes.
- NA-09: proactive objective discovery with explicit standing grants, quotas,
  escalation and useful-idle behavior.
- NA-10+: wider federation, dynamic commitments, project knowledge and interfaces,
  only as demanded by validated use cases.

Do not rewrite the current codebase to match the diagram. Establish a behavioral
baseline, expose the true phase state, and refactor only where a reproduced
failure or interoperability requirement justifies it.

## 8. Open decisions

How does Yuki authenticate and represent tasks? Which transports can reconcile
uncertain delivery? Which commitments need peer-visible cancellation and which
are purely local? What is the minimal sufficient timeout policy? What budget
units should be federated versus private? How should authority be delegated
without widening it? Decide these through conformance fixtures and explicit
owner policies, not by allowing arbitrary model decisions.

This document is a reviewable architectural direction. It does not establish
implementation completion, security certification or new grants.
