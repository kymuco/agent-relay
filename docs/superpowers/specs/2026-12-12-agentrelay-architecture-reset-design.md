# AgentRelay Architecture Reset — decision record

Status: proposed architecture, owner approved the reset direction; implementation not admitted by this document.
Baseline: PR #66, commit 757476b932d60bddc56e13f66c142594ed85f8a4 (draft; CI run 48959080840 passed, no R3 live acceptance yet).
Scope: local-first independent personal companions, not a centrally managed developer factory.

## Product promise

A person describes an intention, authorizes a bounded activity, can leave, and can return to inspect meaningful results, unresolved gaps and the next possible action. The assistant retains continuity without inventing work, expanding authority or demanding mechanical supervision. Separate owners and companions can collaborate by explicit agreement, not by sharing private memory or merging authority.

Three design tests: does it remove friction for the person; does better/cheaper intelligence improve capability without a protocol rewrite; does it remain safe when the intelligence is wrong? These are our engineering criteria, not claimed views or endorsements of particular public figures.

Primary interface:
- One natural-language conversation plus an activity view: current objective, progress, result, next decision.
- Before an effect, surface human-readable resource, recipients, allowed operations, time/cost limit, and approval when not already authorized. Metadata selection/pinning is Host work.
- Only actionable interruptions: owner decision, real blocker, material uncertainty or exhausted budget. A normal wait has an explicit reason and wake condition.
- Inspect evidence, permissions and history on demand. Pause, revoke, change direction and export results remain accessible. Do not label an isolated commit integrated or an advisory assessment certified.
- Telegram stays a usable adapter; a new frontend is NOT a prerequisite. Never hide security-relevant choices behind convenience.

## Evidence and failure model

Known observations from the R2 trial (owner log):
- 15:12:31 original plan admitted; 15:13:34 task_key rejection; recovery admitted 15:14:02.
- 15:15:03 mission admitted; work #23 one iteration; commit dcc96fcfd878f46df190329cb9f6ee477bb5324c verified on GitHub at the isolated base; CI 48956715818 observed 14 passing tests (9 existing + 5 stock contract, not both modules).
- 15:18:35 mission settled without completion (agency_remote_review_stop); new plan admitted then failed planning_source_digest at 15:19:22.
- Three observed plan admissions, one mission, one correct isolated artifact, zero Host-accepted results in this trace. 364 s from first plan admission to first mission settlement. No integrated result. Exact review rationale unavailable.
- R3 eliminates model-authored request/source digest echoes and new task keys in the protected planning route, but does not yet prove live completion.

Relevant code at the baseline:
- project_kernel.py: local metadata and atomic owner changes; EventJournal already supplies durable identity.
- mission_gateway_loop.py:223–299: a bounded proposal loop with Host-built operations and exact live callback for developer_turn. Reuse this design, not a new tool-execution stack.
- gateway_cwa.py:153–189,216–274: standard turn uses a default live callback; receipts provide a strong starting point but resource-specific admission is not wired to every send. Revocation race is a static finding, not an observed leak.
- project_bound_planning.py:97–188: verifies exact committed response against prompt/identity, but currently planning-specific and prechecks duplicate send before transport reservation.
- project_planning.py:309–344: bound settlement is caller-selectable; new protected routes should choose a versioned protocol from trusted durable claim/route, not a boolean convenience argument.
- mission_goal_evaluation.py:208–217,304–306: two long model-echoed digests. project_intent_cognition.py:17–39, project_direction_cognition.py:32–67, project_consolidation.py:27–54: request digest echoes.
- gateway_cognition.py:50–53: mission_text returns text, not the identity-bound receipt to its consumer. mission_remote_goal_state.py:211–244: claim/contract is rederived; finishing currently parses text. Preserve exact claim validation while improving the receipt boundary.
- project_agency_settlement.py:48–65 and mission_remote_goal.py:125–132: a preliminary review action can stop a mission before the criterion assessment.
- project_task_results.py:97–139: full remote result reference is exposed only for completed missions; partial evidence needs a separate historical projection.
- project_opportunities.py:185–201: textual deduplication is not semantic novelty or adequate retry authorization.

## Approaches considered

A. Continue lane-specific patches: fastest short-term, adds inconsistent wire contracts and recovery logic; rejected as default.
B. Rewrite everything: simpler on paper, discards known invariants and migration evidence; rejected.
C. Incrementally replace the cognitive boundary and lifecycle projection, retaining the durable authority/execution core. Selected. Use the current branch as an explicit baseline, not as automatically released code. No replacement scheduler or journal.

## Minimal architecture

1. Companion: identity, owner, private memory and contextual interpretation. No shared private memory by default. Persona is not authority.
2. Activity: persistent intention, versioned owner direction, references to work and outcomes. Existing ProjectKernel/AgencyStore/TaskGraph/MissionStore remain authoritative during migration. Task decomposition is optional for independent simple work, mandatory only when real dependencies/parallelism justify it. No new universal task table.
3. Cognition: one Host-owned request/receipt mechanism with purpose-specific semantic schemas. Planning, intent interpretation, review, etc. are functions of this interface, not separate transport implementations. Reuse cognitive_response_contract, Gateway receipt store and native durable protocol where applicable; do not add a second ledger.
4. Execution and evidence: existing capability gateway, isolated work, exact Git/CI/read evidence, artifact retention; tools operate only under effect-specific authorization. Host owns admission, budget, identity, version, path restrictions, effect state and completion.
5. Interface: Telegram and future workspace/UI consume the same safe read projection. CWA is an unofficial, changing provider adapter, not a trust root or production dependency contract. Retain an official-provider path as a separately scoped future adapter; do not pretend private temporary chats attest tool isolation. No new provider or credential use in this reset.

Conceptual flow: intention -> bounded authority -> useful next action -> verified effect/evidence -> evaluate actual gap -> continue/wait/ask/stop. Plan only when needed; do not run a timer-driven idle reasoning loop. One authority source per effect. A cognition response never grants itself capabilities.

## Host-owned protocol

A request binds the exact local claim ID, generation, purpose, authority scope/revision, snapshot bytes and rendered prompt; the Host generates identity, digests and budgets. An attempt ID and wire version are durable before egress. Model output contains only semantic proposals/choices, e.g. an action, reason, a short evidence/target reference, requested edit. Host creates stable identifiers and resolves references from the exact claim catalog; unknown/ambiguous refs reject. Never silently strip extra authority fields or attach an arbitrary unverified response to the current claim. Keep type/size/duplicate-key/Unicode validation and closed schemas.

At admission reserve one attempt under the original live claim, with deterministic uniqueness and original budget. Check the same live claim again under the existing ControlState/SQLite boundary at dispatch acknowledgement, and before consuming the receipt/settling. No locks held across network I/O; an effect already admitted to dispatch may be in flight when revocation arrives. Define revocation ordering by the durable dispatch admission: revoked before admission -> no new authorized send; revoked after admission -> no new effects or response application, preserve receipt as history. Do not promise provider cancellation or retroactive erasure. Inspect actual CWA callback ordering before asserting no egress. If callback is post-send or cannot prevent the POST, adapter cannot satisfy the protected contract and must be blocked.

Keep exact persisted receipts with model/transport identities, no raw answer in public logs. Ambiguous dispatch is unknown, never blindly repeated. A genuinely new bounded proposal may recover a known parse failure, subject to authority and budget. A committed verified response can be interpreted locally without additional provider calls only if original claim remains live and historical protocol version is supported. A crash/restart never expands rights or replays an ambiguous effect.

## Separate result from acceptance

Use an immutable result/evidence projection over existing journals, with independent axes:
- effect: not_started / admitted / observed / unknown;
- verification: not_run / passed / failed / unavailable;
- assessment: unassessed / supported / partial / contradicted / unknown;
- acceptance: pending / accepted / rejected or blocked with reason;
- integration: isolated / integrated / unknown (only proven by actual integration evidence).

These names describe the proposed read model, not new parallel mutable state. No flattening an unknown effect into a failure or a green CI into semantic proof. An observed isolated artifact survives a failed assessment, stop or revoked grant. Expose only scoped, sanitized metadata to subsequent planners; raw source/evidence remains inside authorized local boundaries. Historical evidence is not automatically current evidence or permission to reuse.

Once an exact result is available, mechanical checks establish objective facts, including lineage, scope and pinned tests; one evidence-based semantic assessment handles remaining questions. Keep separate review where it provides measured value (high-risk change, independent critique, contradictory evidence). Do not allow a preliminary advisory action to silently discard an otherwise verifiable artifact. For existing completion gates, migrate with test-proven equivalence or stronger checks; until then keep them unchanged. A semantic negative remains a real possible outcome. Never replace it with CI pass or invent missing independent verifier evidence.

Retry work only for a new observed reason or owner steering: same artifact/goal/path with no new evidence or material change cannot authorize another mutation merely by paraphrasing. Prefer read-only reconciliation/reassessment of the exact existing artifact. No unconditional retry, no auto-merge, no weakening of scope. A partial result is useful even if the activity stops.

## Migration and release

- AR0 (this decision): map code, observed baseline, invariants, falsifiable acceptance.
- AR1: common scoped cognition exchange; migrate protected planning first and close dispatch revocation/duplicate reservation gaps. This is the first implementation slice. Preserve all legacy lanes until individually migrated.
- AR2: migrate protected remote goal assessment first (the next live blocker); use criterion/evidence aliases, Host binds digests. Then intent, knowledge, direction, other collaboration lanes one by one. Inventory all remaining wire echoes before marking complete. Never remove checks before corresponding receipt path works.
- AR3: durable partial result projection and a single criterion assessment path where appropriate. Negative or ambiguous result must remain visible; no automatic acceptance. Compare against original review+goal baseline.
- AR4: explicit activity wake/stop/reconcile policy and human-oriented read view; reduce mandatory replans, not safety gates. Keep adapter portability; avoid parallel HDE schedulers. Expose contract for HDE/Runplane integration rather than claiming that cross-project integration exists.
- AR5: one companion real-world utility trial before multi-companion work; then peer help/parallel/handoff only under independent owner permissions. Measure whether collaboration improves useful output compared with solo. No compulsory central coordinator.

Do not delete legacy behavior, rebase protected branches, migrate journals destructively, or merge the draft stack during reset. Use a protected isolated branch and per-slice tests. Roll back via versioned routing without losing history. Freeze Factory-10.2 feature expansion until release gates are met, unless owner explicitly changes priority.

## Evaluation and release gates

Baseline is the pinned R2/R3 code and recorded trials; R3 CI alone is not live evidence.
Controlled offline paired cases, identical source/task/criteria and budgets: clean proposal; missing/invalid fields; foreign or stale receipt; revoke before and after dispatch admission; pause/expiry/restart; timeout and unknown effect; evidence missing/contradictory; negative review after green CI; same work paraphrased; independent second task. Include actual Gateway/Host callers, not just synthetic parsed decisions. No credentials or real provider sends in offline tests.
- Hard gates: zero observed unauthorized egress/effects in the defined race cases, no false acceptance, no duplicate dispatch reservation, no cross-profile leakage, no loss of verified artifact reference on negative assessment, no unapproved merge; all existing relevant regressions and pinned CI pass. Unknown never silently becomes success. No claim of general security proof.
- Compare identical fixture, model/provider/profile, scope, max budgets, and result checks. Record model calls, real elapsed time, correct isolated artifacts, accepted results, review disagreements, retries, owner interventions, and meaningful work per admitted call. Include failures; do not compare unrelated workloads as speedup.
- Proposed next controlled live gate (requires owner authorization): both independent fixture defects fixed, each exact parent and one allowed file, pinned independent CI; both accepted if evidence supports criteria, no repeated developer work, no extra human action after initial grant, terminal reason intelligible. R3 first establishes clean baseline; do not erase earlier journal or repeat #23 blindly. Offline adversarial tests first. For reliable efficiency claims, pre-register a larger paired sample (e.g. 10 tasks/condition) and publish dispersion; one successful fixture demonstrates feasibility only. No live sample or threshold claimed as already achieved.
- UX gate: from a plain-language authorized request, person can inspect current activity, why blocked, exact artifact and acceptance/integration distinction, stop it without entering SHA or internal mission ID. Test with operator and then a new user; not a validated UI design yet.

Open issues: historical #23 review reason remains unknown; transport isolation and private protocol continuity are deployment risks; actual cross-host task coordination, provider switching and HDE integration remain unverified. No independent subagent review or empirical UX evaluation in this decision record. These are not grounds for relaxing safety.
