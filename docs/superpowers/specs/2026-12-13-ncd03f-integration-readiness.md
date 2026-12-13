# NCD-03f — external evidence and integration readiness

Status: proposed first slice and pinned integration passport; not runtime code, approval, merge, or live acceptance. Owner has agreed to the ongoing roadmap. This document narrows the next experiment rather than creating another execution system.

## Observed baseline and candidate

- main: 71b427262b09e73b2050957dbead5f1aa74167da; tree 3a948dc1727c61c5187cf6305d48ab5939ceaa4a; LICENSE and README.md only.
- PR #103 draft: 8d596699deaf74d64c148061cf4170fc7813c957; tree 084c1be1587ab5acb259b2c67c33166bdff9f660; base 2fe58805c1e090436199fbd33a849dbc5f865c68. Not merged.
- GitHub compare reported merge base equal to main, ahead_by=1006, behind_by=0, total_commits=1006. Compare file list returned 300 paths; do not treat this capped list as the full diff.
- Separate recursive tree inventories (not truncated): 2 baseline blobs, 463 candidate blobs; 461 added, 1 changed, 0 deleted; 214 added paths under tests/. .env.example, requirements.txt and .github/workflows/unit-tests.yml are added. Counts describe paths, not test cases or quality.
- Open draft PRs #88–103 have sequential matching base/head branch tips. This is an observed suffix of the stack, not a full review of all intermediate ancestry or an authorization to merge.
- RED b05a8c312d85634b596ee7aa0778c5f69e532308: CI 49092042724, 2054 tests in each selected Linux job, exactly one owner consistency failure. Corrected candidate run 49092339222, job 151011477265: 2054 tests, OK; original failing test explicitly passed. Observed job status at preparation:
- windows-smoke / 151011476969: completed / success
- unit (ubuntu-latest, 3.11, selected) / 151011477185: in_progress / not observed
- unit (ubuntu-latest, 3.11, default) / 151011477236: completed / success
- unit (ubuntu-latest, 3.14, default) / 151011477265: completed / success
- unit (ubuntu-latest, 3.14, selected) / 151011477317: completed / success

## NCD-03f: minimal external intelligence event experiment

Product hypothesis: an independent companion's useful, new evidence can help an existing activity without the owner having to repeat the entire goal. Merely receiving a message is not evidence that it is useful, true, or authorized.

Existing boundaries: native_worker_route.factory_from_env rejects collaboration_enabled and Project Kernel in standalone Native. collaboration_protocol validates peer envelopes and has bounded review results; collaboration_transport.sync_once stores receipts before acknowledgement, deduplicates, and has no cognition/native work; collaboration_attention.peer_watermark is only a cached readiness hint. None of these establish authorization to resume an arbitrary Native activity. Do not flip collaboration flags, reuse raw peer text as a developer instruction, or open a second scheduler.

First controlled case, before general peer automation: one already admitted Native activity waiting on exact evidence, one separately authorized peer review of its exact isolated artifact. Use the existing peer review receipt/transport only if actual code inspection proves an authenticated, scoped read path compatible with standalone Native. Otherwise keep peer observation unavailable and document the missing bridge. The peer receipt is advisory; verify exact repo, branch/commit, sender/recipient and original owner/activity permission; no raw private memory exchange. Reuse current event journal and activity projection; no new universal event broker. Only one materially new, explicitly anticipated observation may make a bounded semantic assessment eligible. A peer assertion cannot replace independent CI or acceptance; no repair, publication, new task, or merge from the event alone. Owner may separately grant an action. Preserve stop, stale generation, duplicate/unknown, restart and bounded budgets. Do not automatically send notifications.

RED before production change: actual current Host/journal fixture with a matching admitted review receipt makes exactly one assessment eligible; wrong peer/recipient/repository/commit/activity or generation makes none; repeated receipt and restart never repeat a model dispatch; ambiguous response stays unknown; no raw peer instructions acquire authority. Test positive and negative receipt provenance, same local snapshot, missing transport, disabled feature, stopped activity, and another independent activity. If the existing CI evidence path suffices for the single-companion trial, do not invent peer infrastructure merely to mark NCD-03f complete; defer the unsupported peer case to AR5 with an explicit gap.

## Integration & Utility Gate

Keep exact candidate checkout in an isolated test profile. No force update/rebase of protected branches, no production profile reuse, no merge. Verify ancestry/tree, config defaults/compatibility, dependencies, journal initialization/restart, rollback using original preserved state and an older pinned checkout. No destructive migration or deleting pending history. Include full Windows matrix before a release decision; current draft smoke is not full Windows acceptance. Read actual environment locally without exposing tokens.

Compare paired identical bounded tasks on the same approved fixture, model/profile and resource budget: A manual native chat, B one-turn Native, C continuous Native. First one feasibility trial per mode, then at least three matched repetitions per mode before quantitative comparison. Preselect tasks and independent criteria, randomize order where feasible, preserve unsuccessful/unknown runs. Measure elapsed time, actual human intervention count, useful independently verified artifacts, exact CI and assessment/acceptance/integration separately, provider calls/cost if observed, duplicate effects, cross-owner disclosure, unapproved actions and merges. Include a non-development read-only artifact/research task only when a supported capability and evidence contract exist; otherwise mark unsupported. No extrapolation from synthetic CI to live utility.

Hard stop: any observed unauthorized effect, cross-owner disclosure, duplicate mutation, unapproved merge, lost evidence or false acceptance. Record unknown rather than declaring failure/success without evidence. Existing intermittent Telegram recovery failure remains unresolved; isolate/reproduce on exact candidate and capture timing and control/cursor/outbox states before claiming reliability. No user-facing ETA or guarantee of cancellation after dispatch. The operator decides actual live execution and final integration separately.

UX: owner should identify the goal, latest verified result, why waiting, next needed decision and whether result is integrated, without looking at internal IDs. Existing /activity shows alias/time and bounded evidence; goal identification and visibility of older activities are still limitations. Compare actual comprehension time and errors rather than inventing usability scores. Do not build a frontend first.


## NCD-03f source compatibility review and decision

Inspected exact candidate 8d596699deaf74d64c148061cf4170fc7813c957.

- native_worker_route.py: factory_from_env explicitly rejects collaboration_enabled, project_kernel_enabled, mission execution/cognition, natural work and Factory features in standalone Native. Merely enabling the existing collaboration configuration is not a valid way to receive peer evidence in this mode.
- agent_relay.py: collaboration initialization at lines 1402ff is conditional on collaboration_enabled; _tick_collaboration (3566ff) is a combined exchange, not a single preauthorized Native evidence read. _scheduler_cycle (8300ff) already invokes deferred native CI, goal assessment and bounded successor paths.
- collaboration_github.py: GitHubDiscussion.authenticate compares the authenticated numeric account ID; comments are bounded and restricted to configured threads; event verifies the author numeric ID against sender. post is a write operation. collaboration_state.py: _apply checks identities, repository, thread and durable duplicate consistency; receive records a scoped event. These are useful primitives, but none of the inspected interfaces binds a peer receipt to a specific preauthorized Native activity and its one-shot assessment.
- Decision: keep the existing prohibition. Defer automatic peer-receipt activation to the later AR5 collaboration experiment, not mark it implemented. For the single-companion Utility Gate, external CI observations are already a meaningful event source; do not add a bridge merely to finish a milestone. Revisit only after an actual single-companion result and an independently admitted peer-review use case. No new runtime behavior or scope expansion in this revision.

Operator readiness gap: .env.example omitted the standalone Native and activity ACK flags and described private messages as categorically rejected. The documentation-only template change adds disabled flags, explains the narrow owner DM exception, and leaves AGENTRELAY_EXECUTION_MODE commented (the parser rejects any explicit value other than native). It does not activate a profile. See the separate operator runbook for a bounded feasibility trial. Do not substitute a copied environment for the required local permissions review.
