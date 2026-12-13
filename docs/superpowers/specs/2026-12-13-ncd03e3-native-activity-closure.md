# NCD-03e.3 — Native Activity closure and utility gate

Status: owner agreed to continue the existing roadmap and add an integration/utility gate. This is the test-first design contract, not implementation or live acceptance. Baseline PR #102, head 2fe58805c1e090436199fbd33a849dbc5f865c68, CI 49085653228 attempt 2 success. Attempt 1 failed an existing transport recovery test; root cause unresolved. No merge or change of provider authority is admitted.

## Product behavior

A person gives one bounded goal. After a preauthorized repair, AgentRelay retains the exact child result, waits for its own evidence, evaluates it once in the same original Native activity, and reports what is supported or still missing. It must not require a human to announce that CI finished. Show a concise outcome, why waiting or blocked, and whether a decision is required. Reveal evidence and history on demand. Do not invent percentages, completion, integration or certification.

## Source-grounded decisions

- agent_events.py: AssessmentWaits._transaction and work_ci_reobservation.bind_event validate the exact original event. bind_event accepts exactly one terminal event for a work ID; do not manufacture a second work event or substitute the child SHA into that persisted root binding.
- native_successors is already a durable once-only repair reservation; retain its original result and original root assessment. Attach child closure to that same event in the existing journal, not another database, scheduler, grant or work record. Choose the smallest additive storage change after RED; no destructive migration or rewrite of historical evidence.
- agent_relay.py: reuse _tick_native_ci_wait, its lock, scope callback and scheduler; share the existing bounded read policy (at most eight attempts, cooldown and rate-limit handling). Revalidate original action claim, generation, owner, project, account, pinned activity chat and unchanged snapshot at reserve, before I/O and before settlement. Revalidate child identity from persisted verified_commit. No implicit fallback to Managed Gateway. Check actual capacity/fairness when both root and child waits coexist.
- gateway_trusted_workers.py: use the original activity lane and original snapshot. Extend the existing assessment prompt path for the child, explicitly naming original SHA/CI and child SHA/CI as distinct historical facts. Do not pretend the WorkState snapshot now contains the child or treat its original summary as the repaired summary. Native no-tools instruction is not a connector sandbox. Preserve one-shot durable reservation and no replay after unknown.
- native_goal_assessment.py: validate the report against the exact child SHA and original event ID. A semantic proposal is only data. The original grant has already been consumed; no further repair, merge, task completion or widened authority follows from a report.
- Existing read projection: keep successor.result intact; add bounded closure facts only. No raw prompts, account tokens, private context, chat ID or private tool results in projections. A returned assessment remains developer_reported_only.

## Test-first API contract

Existing AssessmentWaits gets reserve_successor_poll(generation, now, allowed), finish_successor_poll(reservation, ci, now), reserve_successor_assessment(generation, allowed), finish_successor_assessment(claim, report). Root binding remains exact; child commit_sha is a distinct field in claim/reservation. Initial valid terminal child evidence can become ready without an extra read; otherwise bounded reads target only the child SHA. Evidence older than original failed CI or the already observed child result is not fresh. Only verified_commit can open closure. Pending/unavailable must not wake semantic assessment. Rate-limit, not-configured, exhausted, revoked and unknown stay intelligible; no indefinite polling.

Projection: successor.closure includes phase and retained terminal ci/report when available. Ready -> durable reservation -> returned or unknown; no replay across restart. Keep root report and original successor.result byte-equivalent. Never set execution_authorized, semantic_certification or task_status_changed from the closure. An already admitted provider call cannot be retroactively cancelled. No additional model sends after revocation, and no response application after a stale generation.

## Implementation plan (RED first)

1. Add the included real-journal acceptance tests; run them on unchanged production baseline and verify they fail for missing closure support, not for fixture or import defects. Do not disable or change existing tests/CI.
2. Implement child observation/assessment persistence in AssessmentWaits with exact binding checks and single-use reservations. Add cases for stale reservation, poll budget, rate limits, invalid evidence chronology, pending/no CI, unchanged/not-dispatched, revoked context and negative/uncertain reports. Run targeted RED/GREEN and full suite.
3. Integrate into existing Host scheduler/locks and trusted Native activity context. Extend test_native_worker_route.py: actual callback path, pending-to-terminal, original chat after restart, second activity independently progressing, stop before/after reservation, changed original snapshot/account/project, failed child CI and no second mutation. Verify all writes stay isolated. The same model report is not independent semantic certification.
4. Verify read projection and human-facing status. Reuse existing /activity where compatible; if it does not yet expose Native activities, do not claim it does. Prefer a minimal safe projection over a separate frontend. Test private recipient, no leaked context, stale state, blocked/unknown, no fabricated progress. No automatic publication of private results.
5. Pinned full CI plus adversarial differential review. A green workflow establishes its observed tests, not live acceptance. No deployment or merge from this contract.

## Integration & Utility Gate (after NCD-03f, before AR5 expansion)

Reconcile the stacked drafts into a single inspectable candidate without rebasing protected branches or assuming main contains them. Verify exact ancestry/tree, migration/rollback, all relevant CI; integration into main requires a separate owner decision. First use an authorized isolated live profile and immutable fixtures, then real bounded tasks. No extra provider access or credential transfer is admitted by this plan.

Compare identical tasks, model/profile, resource boundaries and budget: A manual native chat, B one-turn native work, C continuous native activity. Log elapsed time, human interventions after the initial grant, useful verified outcomes, failed and unknown effects, duplicate work, cost/calls when observable, false acceptance and completion. Preserve failures. Use at least one non-development research/artifact task as a feasibility probe when its capability is actually supported. Preregister paired repeated tasks before quantitative claims; one success proves feasibility only. Compare multi-companion collaboration later against C, not an artificial baseline.

Hard gates for the tested cases: no unapproved effects or merges, no duplicate mutation, no cross-owner leakage, no lost evidence, no false acceptance, explicit uncertainty. User should identify objective, latest result, why waiting, next needed decision, and whether it is integrated, without reading internal IDs. Verify stop and restart semantics and provider/account limitations. No percentage of intellectual completion.

Open issues: baseline transport failure not diagnosed; standalone Native connector privileges not technically sandboxed; no complete live end-to-end closure or real UX result yet. CWA is an unofficial provider integration. This draft adds no production behavior and no runtime authority.
