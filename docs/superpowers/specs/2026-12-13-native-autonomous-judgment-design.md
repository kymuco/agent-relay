# Native Autonomous Judgment and Delegated Responsibility

Status: owner agreed to the direction in conversation, 2026-12-13. This document records a proposed engineering design and migration, not admission of new external effects or approval of a new security boundary. Pinned source baseline e1b4ff7a55d9f88e69b4e1ea29e37b7216e6b55b, tree d21c30c0cce03ee5a3ecde0fd2da05b8707d726c, draft PR #103. Preserve the integration candidate and legacy routes.

## Evidence and motivation

Transport: baseline CI 49098887581 passed 5/5; four Linux suites each 2063 tests. Final separate experiment #106 head e520a21fed63785f1487b3ddebcd991e001b24de, CI 49099899218: all four Linux jobs 2064 tests OK (24/24 additional traces), Windows smoke OK. Earlier #104 (23/24, actual outbox fence) and #105 (21/24, fixture observer defects plus one original acceptance failure) remain historical evidence. Corrected observer changes the measurement method; the final series is bounded non-reproduction, not proof of production reliability. Do not merge experiment files. Stop routine repeatability runs. Full Windows and live acceptance remain open.

The 2026-12-12 architecture reset already specifies intention -> bounded authority -> useful next action -> verified evidence -> evaluate gap -> continue/wait/ask/stop. The owner supplied a parallel Codexia discussion about Autonomous Judgment, Self-directed Planning, Initiative, Self-evaluation, Attention, Continuity, Delegated Responsibility and Value of Further Computation. The supplied discussion describes principles, not verified Codexia implementation.

Observed constraints in this AgentRelay baseline:
- native_goal_assessment.py: report_record/prompt_for: goal_state independent in stored report, but next_step allows finish only if satisfied; otherwise continue/wait/ask_owner. Assessment prohibits tool calls. Child assessment explicitly says grant consumed.
- native_successor.py: eligible requires original [repair-once] command, failed CI, not_satisfied and continue. run_repair rechecks exact base, lineage and fresh failure. One child receipt.
- agent_events.py: reserve_successor consumes a unique root-event reservation; native_successor_closures ends in child read-only assessment. Poll attempts <8 and shared pending capacity 4 are operational limits, not evidence of satisfaction.
- agent_relay.py: _tick_native_ci_wait, _tick_native_goal_assessment, _tick_native_successor use saved scope, generation, single-worker lock. _native_closure_scope authorizes read-only follow-up. _native_goal_assessment_scope reconstitutes original admission and binds immutable snapshot/owner/conversation.
- native_worker_route.py: explicit only, remote GitHub route, native worker adapter explicitly NOT a connector sandbox. gateway_trusted_workers.assess_saved_goal uses persistent developer chat; prompting is not technical capability restriction.
- native_private_activity.py: historical scoped owner DM projection; does not accept results. No complete AttentionNeed delivery lifecycle.

## Product contract

Human delegates an intention with a grant, not an obligatory sequence of stages. Intelligence owns judgment; runtime owns authority. The model may investigate, revise strategy, request evidence, act within admitted capabilities, assess, wait, ask or stop in any useful order. No required research->implementation->CI->repair sequence. No model wake solely to keep a loop alive. An unfinished objective may rationally stop. Computation stopped != objective achieved. A green CI is evidence, not achievement. Distinguish model assertion from Host acceptance and integration.

Value of Further Computation is a semantic judgment of expected improvement, resource cost, risk, uncertainty and opportunity cost. Do not require numeric scoring, a fixed number of feedback passes, or mandatory self-critique. Runtime may impose independently authorized time/cost/token/API/operation limits, concurrency, rate limits and finite observation windows. Exhaustion is a resource hold, never a success criterion. No unlimited computation, effects or permissions. Continuation cannot be manufactured by paraphrasing an unchanged failed action.

## Chosen approach

A. Increase repair count or relax failed-CI eligibility alone: rejected; changes a script's length rather than giving judgment.
B. Remove all gates and send autonomous native turns: rejected; prompt-only restrictions cannot enforce actual connector authority, ambiguous effects could replay.
C. Version the semantic judgment boundary, then introduce explicit goal-level grants and durable event-driven continuation using existing admission, journal, cognitive receipt, worker and verification mechanisms. Selected. No parallel scheduler or universal task graph; no destructive migration. Old [repair-once] grants retain exactly one repair and old readers retain their wire contract. New route off until technical capability and evidence gates pass.

## Target architecture and security constraints

An activity holds original owner intention, authority revision, allowed resources/actions, expiry and independently accounted resource envelope, current context and immutable observations. A semantic decision is advisory data, not an authorization. Host binds identity, generation, current evidence snapshot, attempt/receipt and exact resource references. Use one authority source per effect. Resolve evidence references from Host catalog; model cannot invent receipts, budgets or change permissions. Recheck scope at reservation, pre-egress admission and settlement. No network under control/DB locks. Revoke before admission prevents dispatch; after admission may be in flight, historical receipts retained, no new effect. Unknown never silently retried; reconcile with read-only exact evidence or ask owner. Reject stale/foreign/duplicate/unsupported response before application. Reuse cognitive_response_contract where adapter supports actual pre-send admission and verified receipt; otherwise fail closed.

A new goal grant is explicitly authorized, not inferred from historic owner messages, [repair-once], a model recommendation or a CI result. First effectful capability remains isolated same-repository/same-branch work, no merge/deploy, no new repository/account, no credentials, no cross-owner memory. Provider-native tool capability must be technically restricted to the grant or delegated through an enforceable Host/isolated executor; a text instruction and post-hoc Git lineage do not sandbox a broad connector. Until demonstrated, restrict experimental continuation to tool-free semantic evaluation/offline fixtures or technically enforced read-only observations. Native is a preferred semantic environment where eligible, not a security exception. No automatic fallback to Managed routes.

## Semantic contract (first slice proposal)

Keep goal assessment separate from disposition. Versioned v2 semantic record in native_goal_assessment.py, separate strict parse/validate entry points; old report_record, parse_report and prompt_for remain unchanged. Model returns exactly schema (agentrelay.native-judgment.v2), goal_state (satisfied/not_satisfied/uncertain), decision (continue/wait/ask_owner/stop), reason, description, success_condition, evidence_refs, stop_reason. No execution args, owner/repo/grant/digest/attempt IDs authored by model. Host receipt binding is outside semantic JSON. Evidence refs are opaque aliases of supplied facts; empty allowed only when not claiming supported achievement. They are references, not proof of correct interpretation. Closed fields, bounded UTF-8, existing strict parser rejects duplicate keys, no control/surrogate characters.

continue: nonempty proposed useful next action and success condition; no mandatory stage, any goal state is allowed (e.g. verification of a currently believed satisfied result if material uncertainty remains); no stop_reason.
wait: nonempty missing observation/event description and success condition; no stop_reason; Host later resolves an allowed observable wake condition, not an arbitrary model timer.
ask_owner: nonempty specific necessary decision and resolution condition; no stop_reason; not automatic permission.
stop: empty description/success_condition, stop_reason achieved/no_further_value/blocked. achieved requires satisfied plus at least one known evidence reference; other reasons require not_satisfied or uncertain. Model-reported achieved is still advisory. Runtime budget exhaustion, revoked, unknown effect and unavailable capabilities are separate Host states, never model-issued achieved. Stop without achievement retains partial result. Contradictory or insufficient evidence remains separately visible.

No model tool call in this first semantic contract slice. No new live routing, new grants, budget consumption, or auto-execution until later phases. Capability admission and actual completion certification are NOT provided by schema validation.

## Migration and falsifiable evaluation

AJ-01: offline versioned judgment contract, test parser and prompt round-trip on pinned fixtures including successful CI + continue, absent CI + research, negative CI + stop without achievement, wait/ask, changed strategy, satisfied evidence + stop, invalid authority fields/foreign refs. Preserve legacy contract. No runtime callers.
AJ-02: scoped durable advisory continuation in one owner/activity, reuse existing reservation and receipt identity; demonstrate same context across restart, exact evidence wake, duplicate suppression, stop/revoke. No new effect grants; technical read-only barrier must be demonstrated before live read-only usage.
AJ-03: explicit versioned delegated grant with enforceable capability boundary, resource accounting and expiry. Reuse isolated Git/CI evidence; validate initial and successor authority identically; test at least three useful semantic continuations where evidence justifies them and early stop where it does not. Three is a test scenario, never a runtime iteration limit. Do not require failure to continue; no effect repetition on unknown.
AJ-04: WorkCompletion and AttentionNeed read projection and scoped delivery, distinguish completed, stopped partial, waiting, blocked, resource hold, revoked and unknown. Model judgment separate from evidence/acceptance/integration. Owner can change direction, revoke, inspect or authorize an extension; cannot silently expose to group/peer. Reuse private activity view; no new frontend requirement.
AJ-05: Integration/Utility Gate with full Windows and disposable local profile, matched useful real project tasks and same authority/resource envelope; record human interventions, verified outcomes, false acceptance, uncertainty, useful progress per resource and elapsed time. No live trial until explicitly authorized. AR5 collaboration after single-companion utility; HDE contract shared conceptually with Codexia, not forced common code or implied integration.

Hard acceptance: no unauthorized dispatch, no unknown effect replay, no cross-owner exposure, no loss of observed artifacts, no stale generation admission, no false achievement from budget or CI, exact original legacy behavior. Offline cases are necessary, not a general security proof. Include unsuccessful cases and compare with legacy [repair-once] on same goals/criteria/allowed resources. No numeric measure of autonomy derived from one fixture.

## Interaction design

Primary display answers: what is the goal, what has been learned or produced, why active/waiting/stopped, and what decision (if any) is needed from owner. Show latest verified evidence and uncertainty; details on demand. No compulsory reporting of every reasoning turn or count-based progress bar. No false certainty from green color. Owner pause/revoke accessible; attention only for material decisions or real blockers. Budget remains visible on demand and explicit when exhausted. Keep separate result from acceptance. Initial grant confirmation summarizes scope and effects in plain language. No actual new interface or usability testing yet.

Design lenses: simplicity for the person, increased usefulness with stronger intelligence, robust control when intelligence is wrong. These are engineering interpretations, not claims of endorsement or personal views of named leaders. Manual source review only; independent audit not performed.
