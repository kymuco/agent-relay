# Factory-10.0 — Personal companions, adaptive execution

Status: architectural decision proposal and acceptance plan, not an activated runtime.
Audit baseline: 5c2c710edda17370490ead54ed16d4e8ffa96dd5 (Factory-09a PR #57). Repository ID 1466780630.
Supersedes the mandatory negotiation-first workflow as the product default, not its authority/evidence invariants. Architecture v2 already specifies no mandatory dialogue and no fixed two-task recipe.

## Product

A personal companion belongs to its owner, carries its own private context and goals, and can independently make useful progress within explicitly granted scope. Two companions of different owners can cooperate voluntarily on a shared project without pooling private memory, inheriting each other's permissions or needing a permanent leader. Collaboration is a capability, not a precondition for work. Dots and Duet inspire the product experience, not an asserted knowledge of their private internals.

## Evidence and diagnosis

The first Factory-09 trial produced an independently authored initiative and proactive help. In the resumed Factory-09a trial, Issue #2 in kymuco/factory-live-09 contains a human-requested recovery comment (7616757956), a peer response (7616798678) and explicit confirmation (7616836075). The supplied local snapshots show 10 and 6 reserved model turns, 2 and 1 returned agreement attempts, no stored assessments and no contributions. These are cumulative reserved turns, not token counts or elapsed execution time. No accepted code result was observed. The assessor explicitly disallows review-only help; this explains the architectural mismatch, but private null-response reasons were not retained. The first trial is a negotiation regression, not an execution benchmark.

## Existing implementation inventory (inspected at the audit baseline)

| Concern | Existing code | Decision |
| --- | --- | --- |
| Persistent identity and private lanes | agent_profile.py, gateway_personality.py, github_work.ChatRegistry | Retain independent profile/owner boundaries. |
| Goal, human intent, revision | project_kernel.py, project_intent.py, project_natural_control.py | Retain ProjectKernel as local authoritative project metadata. PA-03 natural control currently handles one independent scoped task, not arbitrary goal decomposition. |
| Ready tasks and dependencies | project_task_graph.py, project_opportunities.py | Reuse. Readiness is deterministic. A mixed planning/execution grant can still block ready work on an unresolved planning signal. |
| Standing permission | project_standing_authority.py, project_agency.py, project_agency_admission.py | Reuse explicit revocable parent, rolling debit and atomic child. Existing standing contract is Gateway-specific, one child slot, isolated branches. Do not reinterpret a Native contribution grant as a Gateway grant. |
| Runtime admission | project_agency_runtime.ActivityRuntime, agent_relay._tick_agency_runtime | Reuse deterministic candidate discovery and admission; no model needed to claim a ready local task. |
| Execution and settlement | MissionStore, MissionGateway, project_agency_settlement.py, agent_relay._agency_gateway_projects | Protected route is already wired conditionally; requires actual scope/CI/artifact/cognition configuration. No claim that live09 Native profile uses it. |
| Direct owner work | agent_relay._dispatch_native_action, TrustedNativeWorkers.authorize | Explicit /execute direct/coordinated path already exists. Preserve as baseline/compatibility. Natural Factory route currently forces coordinated. |
| Native autonomous cooperation | TrustedNativeWorkers.try_autonomous_contribution, collaboration_natural.py, factory_contribution.py | Existing peer-bound grant and one-shot agreement route remain an opt-in collaborative protocol. Not a generic solo-task authorization. |
| Peer messages/commitments | collaboration_state.py, collaboration_protocol.py, collaboration_transport.py, mailbox_server.py | Retain typed events and natural dialogue; review for transport-neutral task offers and claims rather than inventing another conversation protocol. |
| Artifact verification | github_ci.py, mission_remote_evidence.py, project_task_results.py | Reuse exact commit/tree/CI observations; never infer integrated dependency from an accepted isolated branch. |

There are two separate control paths, not one missing task ledger: PA project/mission agency and Native Factory work. Local SQLite atomicity does not provide atomic cross-host claims. A common remote task projection is not itself a distributed lock. Protected repositories must never be routed through opaque Native writes. See gateway_route_fence.py.

## Target boundary

- Companion: private owner context, durable goal, advisory planning, initiative and assistance choice.
- Local authoritative control plane: existing project graph and explicit grant, source receipts, claims, stop generation, budgets and exact result evidence.
- Shared work surface: minimal explicitly shareable task metadata, artifact references, dependency readiness, offers/claims/results; no private chat or memory. Owner scopes remain independent.
- Execution adapters: existing protected Gateway/MissionStore or allowed Native route; later evaluate Codexia/Runplane interfaces, do not assume them available or create duplicate execution engines.
- Conversation: optional natural dialogue, never the sole record of task admission or completion.

Solo execution is the default if one bounded ready task fits the local grant. Review is a distinct read-only task pinned to an observed candidate, not an artificial code commit. Parallel work requires non-conflicting scopes and a real dependency or integration need. Assistance, alternative hypotheses and handoff are composed from the same task/artifact/event primitives; not six new engines. Human steering remains higher priority than optional background activity.

A shared authority service or an existing authenticated transport with proven atomic claim semantics is needed before cross-host exclusive automatic claims. Decide in a later ADR; do not assume GitHub comments/labels or two local databases implement compare-and-set. No lease-based replay of ambiguous remote effects. Explicitly reconcile an unknown effect before any retry. Claims and grants are different: a shared claim only allocates responsibility; the local owner grant authorizes effects.

## Incremental work (acceptance gates, not delivery promises)

10.0: this source audit and freeze of default design. Keep Factory-09a negotiation evidence, no ledger deletion or historical schema migration.
10.1a: measure the existing explicit direct owner route on a fresh isolated fixture against the old negotiation trace; confirm exact branch/CI and time to first verified artifact. Do not call this autonomous execution.
10.1b: activate and verify the existing PA standing-authority route on an approved, separately prepared protected fixture, with two independent ready tasks and no planning permission. One profile, one explicit standing goal, no peer agreement. Confirm successive isolated accepted results without per-task owner messages. Inspect existing PA-01/02 live evidence before claiming gaps. If setup is blocked, document exact capability rather than bypassing the route.
10.1c: improve bounded planning-to-execution transition only where measured. Ready tasks should not wait for unrelated advisory planning; unresolved relevant owner constraints still fence affected execution. Make opt-in revisions and tests; preserve old grants, protected route, stop and exact evidence. Native standing solo capability requires its own explicit grant schema and reviewed admission if needed, not loosening ContributionGrant.
10.2: define shared task identity/projection and atomic responsibility claim, with distinct independent owner grants. Same task cannot be admitted twice across participating hosts; distinct non-overlapping tasks can run concurrently. Resolve design/transport with a contention experiment before enabling writes.
10.3: optional evidence-bound review/assistance with explicit recipient scope; reviewer can return findings without a commit. Review does not hold the implementer slot. Risk policy may mandate review; absent optional review is not automatically failure.
10.4: ready-plan execution and verified dependency composition, not mandatory integration for unrelated tasks.
10.5: durable event correlation, wake/suspend/resume and budget-aware priority. Polling remote sources can remain bounded; no idle LLM call just to check whether CI finished.
10.6: evaluate cross-project resource selection and companion initiative; no autonomy claims beyond real evidence.

## Benchmark protocol

Compare solo/direct, legacy negotiation (only when applicable), and adaptive under equal model/executor, fixture root, allowed effects, test contract, resource ceiling and stopping rules. Use separate clean scopes per repetition; retain journals. Predeclare tasks: small defect, two independent components, dependent plan, review-only task, research alternatives, blocked work and restart. Run at least three independent repetitions for exploratory evidence, report individual outcomes and uncertainty; larger sample needed for strong claims. Never force a second commit to satisfy a benchmark.

Record UTC source/admission/first verified artifact/terminal time, model turns by lane (including failed/uncertain), tool and CI outcomes, human interventions, duplicate/unauthorized effects, exact artifacts and independent acceptance. Report incomplete trials rather than exclude them. Separate time-to-first-artifact from end-to-end time and execution quality from throughput. Compare equal acceptance, not just the fastest branch. No speculative quantitative success target before measuring baseline; zero unauthorized effects, duplicate admission or unverified acceptance are hard gates.

## Non-goals for this slice

No runtime behavior change, automatic merge, migration, live09 repo writes, new credential handling, new external service, disabling the old collaboration mechanism, or replacement of Codexia/Runplane. No fabricated external performance evidence. Next code change should be grounded in the existing execution route and a measured acceptance gap.
