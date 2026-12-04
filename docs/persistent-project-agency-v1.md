# NA-09 — Mixed-Initiative Persistent Project Agency

The project outlives its goals, bounded missions, cognitive sessions and
execution attempts. Human direction is part of normal activity, not an
exception. No new authority follows merely from storing a project or idea.
Ragna and peers retain independent local state and owner grants.

## NA-09.1 — Persistent Project Kernel

Opt in with `PROJECT_KERNEL=on` (default off). Requires existing named
profile, GitHub Native Agency configuration and explicit mission owners.
Use the existing EventJournal SQLite database, not a second copy of
MissionStore or WorkState. Additive tables hold persistent project identity,
initial direction, objectives/criteria, exact mission references and a
transactional source/change ledger. No model calls or automatic execution.

Project identity is local UUID, scoped to owner/chat and configured alias
plus exact repository string. One project per owner/chat/alias in this slice.
No implicit matching by repository, task title or latest mission. Explicit
binding of an existing local mission requires exact agent, owner, chat,
alias and repository. A mission belongs to at most one project objective
in this first contract; an objective can refer to many missions, including
terminal ones. Links preserve provenance but neither prove goal completion
nor modify grant, budget, expiry, integration branch or mission state.
Current persisted mission status is read by join, not duplicated, and may
await the normal MissionStore refresh. A generation change or mission
expiry does not delete project metadata. Revoked owner loses access;
configured alias changes fence new writes, while owner history stays readable.
Project IDs do not identify a remote repository across renames/transfers.

Owner-only bootstrap commands (explicit Telegram addressing):
```
/project@RagnaBot register demo | Parser | Improve reliability
/project@RagnaBot objective PROJECT_ID | Implement parser | Tests pass; No breaking changes
/project@RagnaBot link OBJECTIVE_ID MISSION_ID
/project@RagnaBot list
/project@RagnaBot show PROJECT_ID
```
Use actual configured alias, bot username and returned IDs. Reads are
available while paused. Changes require current generation via ControlState.
Duplicate committed source messages return the same result; conflicting
reuse is rejected. Each mutation and source receipt commit together.
No forwarding, bot messages or cross-owner access. Read views cap lists
at ten most recent records with totals; Telegram output is also bounded.

This is a bootstrap interface, not the final natural-language workflow.
No task scheduling, mutable direction, revision, shared consensus, pause
of individual projects or automatic linking yet. Project metadata does
not control existing missions. Incoming Telegram delivery still uses the
existing cursor and startup backlog policy; durability starts at database
commit, not at Telegram receipt. NA-09.2 must fix that for durable intent
ingress before continuous execution. A project has no execution deadline;
only explicit existing grants authorize work.

P01–P07 cover restart/generation, replay, actual MissionStore linkage and
expiry, owner/chat/profile isolation, scope mismatch, rollback and Host
command/stop fences. Run:
`python -m unittest discover -s tests -p "test_project_kernel.py" -v`.

## NA-09.2a — Durable Human Intent Inbox

Opt in with `PROJECT_INTENT=on` and `PROJECT_KERNEL=on`. Explicitly
address the local agent and use an existing project alias owned by the
sender:
```
/intent@RagnaBot demo | I remembered that Android background operation is optional.
/intent@RagnaBot list demo
/intent@RagnaBot show INTENT_ID
/intent@RagnaBot classify INTENT_ID requirement | Android foreground operation is enough.
```
The journal stores exact Telegram text, sender, chat, message/update IDs,
receipt time and immutable project binding. The owner may record one
advisory classification (observation, preference, idea, requirement,
direction, prohibition, assignment, unclear). Original receipt and
interpretation are separate records; no application, grant, task, mission,
publication or LLM call follows. Classification is an explicit bootstrap
operation, not automatic natural-language inference. Subsequent corrections
can be recorded as new intents. Reads include pagination and counts.
Receipt and interpretation remain possible while paused because they are
metadata only, never permission to act.

In direct processing, normal polling and startup drain, addressed intent
updates are processed before cursor advancement, bypassing the volatile
CWA queue. The transaction stores receipt and payload together; exact
replay returns the same ID, conflicting source IDs are rejected. A
storage/cursor error leaves the update unacknowledged by the cursor;
polling retries (startup fails closed). Telegram reply follows commit and
cursor advancement, best effort. A lost reply does not lose the record.
Historical explicit intent commands are captured silently on restart
and, when enabled, on first launch instead of the negative-offset discard
of history; ordinary backlog is not executed. Existing Telegram retention
and 100-page startup bound still apply. Messages already discarded before
opt-in cannot be recovered. Invalid/unauthorized commands do not become
model input. A storage/cursor failure now fails closed: the existing durable
global stop is activated, new work admission is fenced, and explicit
resume is required after recovery. If the stop cannot persist, the host
requests shutdown. Already submitted external calls cannot be revoked.
Persistent failure can still block polling and acknowledgements; this
does not replace separate emergency control. Unknown journal identity
errors are not treated as definitive message rejections. No broad guarantee for ordinary mentions, task
replies or other commands yet.

I01–I11 cover exact replay, scope, interpretation separation, paused
capture, failure before commit, failure after commit, historical drain,
sender filtering and pagination.

## NA-09.2b — Intent Cognition & Advisory Admission

Opt in with `PROJECT_INTENT_COGNITION=on` and
`PROJECT_INTENT_READ_ONLY_ACK=on` in addition to the inbox flags.
Requires a dedicated CWA client, distinct from main, image, mission,
collaboration and Developer/Coordinator clients. The acknowledgement
recognizes a read-only model prompt is not a provider-level tool ACL.
Only explicitly received project intent data is sent; no raw group chat,
credentials, mission history or peer data. A fresh ordinary conversation
per turn avoids sharing context between owners or projects. Reject known
main/registered lane IDs and previously admitted intent conversation IDs.
This is not global conversation identity verification across every
external application or peer.

One durable claim per intent, oldest eligible receipt first, at most one
in-flight intent turn per profile and one scheduler check per 30 seconds.
Claims contain exact source, immutable project scope, title, direction and
control generation, bound by SHA-256. The model returns only digest,
category and summary. Host validates format and current claim, owner,
scope, generation and absence of owner classification before recording
an advisory model proposal. No application, permission, task creation,
mission dispatch or automatic publication. Later owner classification
wins; the model proposal remains historical. An intervening manual
classification or stop fences a late return. No automatic retry after
ambiguous send or restart; interrupted/failed receipts remain readable
and can be classified explicitly by the owner. No model invocation
when disabled or paused. Other independent intent records can continue
on subsequent scheduler turns.

Use existing `/intent@BOT show ID` and `list ALIAS` to inspect proposals
and status. Ordinary conversation routing and automatic plan revisions
remain future stages. NA-09.4 owns live steering and application.
C01–C09 cover source binding, malformed output, owner precedence,
generation/scope fences, restart, identity, oldest eligible selection
and Host thread/stop failure.


## NA-09.3a — Durable Task Graph & Atomic Plan Revisions

Opt in with `PROJECT_TASK_GRAPH=on` and `PROJECT_KERNEL=on`.
A task is durable metadata, not a mission or an execution grant. Each
objective has its own graph revision (initially 0); task identity is
(objective UUID, stable local key). Maximum 64 retained tasks per
objective and 12 operations per atomic patch. Keys are never reused.
Dependencies may reference existing or newly added keys in the same
objective; the complete candidate graph must be acyclic and closed.

An open task is ready only if every prerequisite is owner-accepted.
Cancelled prerequisites remain blocking until an explicit dependency
revision. Terminal accepted/cancelled nodes are immutable. Acceptance
requires prior ready state and explicit owner reason; it is not a test,
verified result, or objective completion. The owner can introduce a
replacement task and rewire open dependants. Independent tasks continue
to be represented independently. Priority 0–100, then creation revision
and key, gives a deterministic advisory next candidate. No dispatch.

Each patch includes exact base_revision. The current generation/owner
and repository scope gate writes through the existing Host command.
The full patch, new state, history and source receipt commit atomically.
Replay of the same source returns its original revision; stale patches
cannot overwrite later changes. This does not yet make Telegram project
commands durable before cursor advancement (the NA-09.2 guarantee is
specific to /intent). Read-only queries remain usable while paused.

Bootstrap interface:
```
/project@BOT plan OBJECTIVE_ID | {"base_revision":0,"ops":[{"op":"add","key":"research","title":"Research","description":"Compare approaches","criteria":["Record alternatives"],"priority":80,"depends_on":[]}]}
/project@BOT tasks OBJECTIVE_ID
/project@BOT task OBJECTIVE_ID research
/project@BOT plan-history OBJECTIVE_ID
```
Patch operations: add/revise (all task fields), accept/cancel (key and
reason). A revise changes only an open task. `tasks` accepts offset;
`plan-history` accepts exclusive revision cursor. Snapshot includes all
bounded graph nodes; the Telegram presentation is paginated. History
preserves original normalized patches. Existing MissionStore and
collaboration ledgers are unchanged. No model inference, automatic
task-to-mission binding, task completion from evidence, or actual
steering at this stage. NA-09.3b will add bounded planning proposals
against exact graph snapshots and admission without execution authority.
G01–G09 cover recovery, readiness, cycles, CAS, replay, acceptance,
cancellation, scope, bounds, history and Host control.

## NA-09.3b — Adaptive Planning Cognition

Opt in with `PROJECT_PLANNING=on`, task graph, intent inbox and acknowledged
intent cognition enabled. `/project@BOT plan-next OBJECTIVE_ID` records one
owner-authorized metadata planning request; `/project@BOT plan-status REQUEST_ID`
reads its disposition. At most four pending requests and one per objective.
The existing dedicated intent client is reused serially, never concurrently;
human-intent classification has scheduling precedence. A fresh ordinary
conversation is used and known work/main or previously admitted intent/planning
conversation IDs are rejected. The read-only acknowledgement is not a provider ACL.

The Host captures exact goal/criteria, repository/direction, full bounded graph,
latest eight project intents (raw body, owner classification and advisory model
proposal), and source watermark. Context capped at 100 KB UTF-8, no silent
truncation of graph. Older intents are counted but not sent; this is not full
project memory. The digest binds claim and generation. New receipt, manual
classification, change to included cognition, graph revision or scope fences
a late result. Owner request grants exactly one add/revise metadata patch
(max six operations); no cancel/accept, no execution, no objective completion.
Empty ops records no_change. The exact validated patch and disposition are
committed with the graph revision in one transaction. Graph history source
message is the owner planning request, not an owner-authored patch; the
planning request stores model decision and revision. Structural checks do
not prove semantic usefulness. New tasks are not dispatched. A request is
bound to generation, but snapshot is taken at claim, not at receipt.
Claimed turns after restart are interrupted, never replayed. No implicit
continuous planning or automatic follow-on calls. Existing /project command
delivery caveat remains; committed requests survive restart.

P01–P07 cover replay, exact revision admission, human intent fences,
malformed/terminal/cyclic patches, recovery, no-change, owner/identity and
Host serialization/stop. NA-09.4 owns live steering and applied direction.

## NA-09.4a — Objective Steering & Selective Review Holds

Opt in with `PROJECT_STEERING=on`, task graph and intent inbox. An explicit
owner command applies a previously owner-classified requirement, direction,
prohibition, preference or assignment to one objective in the same project.
Model classification alone is insufficient. No modification of the original
objective or mission grant. Both exact graph and steering revisions are required.
Select existing task keys or all current non-cancelled tasks with `*`.
The Host derives transitive dependants; unrelated objectives are untouched.
No automatic semantic impact analysis yet; owner target selection is a
bootstrap contract. A maximum of 32 applied intentions per objective is
retained in the active planning context; exceeding it is rejected, not truncated.
No supersession of applied requirements yet.

Applied intent, holds, graph revision marker and owner source receipt commit
atomically. Historical accepted/cancelled task state is preserved; a hold
changes effective readiness to review_required. A held accepted prerequisite
no longer satisfies its dependants, including new ones. Owner review clears
one exact hold against current graph and steering revisions; it does not prove
tests or new execution. Review of downstream tasks does not bypass upstream
holds. Existing holds survive disabling the steering feature while the graph
remains enabled. Graph/intent/planning read models show applied steering.
Planning claims include the applied direction and holds, and steering bumps
the objective graph revision, rejecting stale owner/model patches. Revising
an open task does not clear holds. Unrelated objectives can continue.

```
/project@BOT steer OBJECTIVE_ID INTENT_ID GRAPH_REV STEER_REV | task-a,task-b
/project@BOT steering OBJECTIVE_ID
/project@BOT review-task OBJECTIVE_ID TASK_KEY GRAPH_REV STEER_REV | reason
```

This is task metadata only. No cancellation of in-flight CWA, modification
of MissionStore, execution authority, project pause, shared commitment
revision or dispatch fence yet. Do not treat a hold as proof that an active
mission has stopped. NA-09.4b must connect exact mission bindings to a safe
execution admission boundary before enabling continuous project activity.
The existing /project cursor caveat remains. S01–S07 cover selective holds,
restart, transitive readiness, replan/acceptance, scope, stale planning,
classification, all-target mode and Host control.

## NA-09.4b — Exact Task Mission Binding & Native Execution Fence

Opt in with `PROJECT_MISSION_FENCE=on` and steering enabled.
`/project@BOT bind-task OBJECTIVE_ID KEY MISSION_ID GRAPH_REV`
binds an existing active, not-yet-dispatched local non-shared mission to
one ready task. Exact owner, chat, agent, repo, alias, generation,
goal (task description), criteria and graph revision must match.
No grant widening or implicit task matching; existing objective link
is reused or recorded atomically. Mission creation and binding are
still separate operations; a mission may dispatch before manual binding,
in which case binding is rejected. Atomic task-to-mission creation is
a prerequisite for continuous agency, not supplied by this slice.

The fingerprint covers the task and its dependency closure, not the
whole graph. Graph edits and steering changes atomically invalidate an
active bound mission if its contract changes or readiness is lost.
MissionStore refresh checks the same fence, including at worker admission
and existing permitted checkpoints. Accepted history and immutable
mission grants are retained. Unrelated graph changes do not invalidate
a bound mission. Already submitted external actions may still occur;
no claim of remote cancellation, rollback or verification of late effects.
A replacement mission requires a new grant, not a renewed stale contract.

`/project@BOT mission-pause PROJECT_ID` invalidates the active native
mission matching this local owner/chat/alias/repository and blocks new
native mission grants in that scope, including shared-origin local grants.
`mission-resume PROJECT_ID` removes the fence but does not revive old
grants. `mission-fence PROJECT_ID` shows persisted pause and recent bindings.
Other owner/repo missions are unaffected. These are native mission controls,
not global pause, not legacy work or cognition pause, and do not amend
peer commitments. Existing objective-only links do not imply task binding.
Fences remain enforced even when command feature is disabled. One native
mission slot remains; an invalidated worker must drain its existing slot.
Ordinary project command delivery remains subject to the cursor caveat.
F01–F07 cover exact scope, unrelated revisions, atomic invalidation,
dependency holds, persistence and owner isolation. Actual live remote
steering and reconciliation of late external effects require further
acceptance.

## NA-09.5a — Project Knowledge & Historical Evidence

Opt in with `PROJECT_KNOWLEDGE=on` and Project Kernel enabled. Append-only
project-scoped knowledge events use the existing SQLite journal. A note is
an owner statement (decision, finding, hypothesis, open_question or
rejected_approach), not a verified fact, an applied requirement or a grant.
Optional evidence references identify exact mission/event pairs already
recorded by the Host in the existing linked mission task ledger (first,
second and native tasks). Check project, owner, agent, chat, repo and exact
result identity. The reference stores the SHA-256 of original persisted
result text plus a small historical observation envelope. No worker prose,
current remote claims, inferred test success or automatic semantic
promotion. A reference does not prove the note's conclusion.

Every mutation checks exact project knowledge revision, existing owner
scope and source message receipt. Supersession adds a new record referencing
one active note; retirement removes a note from active context without
deleting history. Keys and old records are retained. Max 24 active notes,
four references per note; history paginated. Existing project command
cursor caveat remains. Note retirement is not privacy deletion.

```
/project@BOT remember PROJECT_ID | {"base_revision":0,"kind":"decision","title":"Use SQLite","body":"Keep one journal"}
/project@BOT knowledge PROJECT_ID
/project@BOT knowledge-show PROJECT_ID NOTE_ID
/project@BOT knowledge-evidence PROJECT_ID
/project@BOT forget-note PROJECT_ID REV NOTE_ID | reason
```
Optional `supersedes` (active note ID) and `evidence` (array of objects
with mission_id and event_id) belong in remember JSON. Knowledge history
supports an exclusive revision cursor; evidence supports an offset.
All active notes and latest six linked ledger results ordered by mission
creation and task number, with total count, enter the planning contract.
A change to this included context or knowledge revision fences an old
planning claim. Existing 100 KB overall context cap still applies; no
silent omission of active notes. Existing knowledge remains included when
the command feature is switched off. No automatic model consolidation,
retrieval across projects, semantic fact extraction or knowledge-driven
mission execution in this slice. NA-09.5b can add bounded advisory
consolidation with explicit provenance and authority separation.
K01–K08 cover recovery, replay, revision CAS, history, source scope,
exact historical result references, planning stale-return fence and
Host control. Synthetic ledger fixtures are not live results.

## NA-09.5b — Bounded Knowledge Consolidation

Opt in with `PROJECT_CONSOLIDATION=on`, project knowledge and acknowledged
intent cognition. The owner authorizes a project-local allowance of 1–12
cognitive attempts for 1–1440 minutes, bound to current control generation.
At most four live allowances with budget. No automatic grant renewal.
The scheduler selects an eligible previously unprocessed linked Host result
(oldest mission/task within a project; lower used allowance first), including
historical results. One durable debit and unique project/mission/event
claim precede each call. Failure, stale return, interruption and no-change
consume the attempt; no blind retry, including across replacement grants.
Uses the existing dedicated Intent client serially after intent and planning,
with a 30-second polling interval. No guaranteed fairness under a saturated
higher-priority lane. Fresh conversation with known identity checks across
the three local lanes. Read-only prompt is not a provider ACL.

The exact context contains project identity, mission goal/criteria,
historical evidence reference/hash, bounded explicitly untrusted worker
report excerpts (only three named text fields), active owner notes and
knowledge revision. Context is capped at 80 KB. Results are limited to
two advisory notes, with no owner-decision category, no execution action,
no requirement change and no owner-note mutation. Validate live grant,
scope, generation and exact context in the same transaction as admission.
A revoked/replaced/expired grant, changed source or owner knowledge fences
late responses. A committed model proposal remains historical even after
grant expiry. Empty notes record no_change. The latest six nonempty
consolidation results plus total count enter planning as explicitly
advisory context; a new included result fences older planning claims.
No automatic semantic verification, promotion, deletion or supersession
of model notes. Owners may record their own considered conclusions via
remember. Current context is not full semantic retrieval.

```
/project@BOT consolidate PROJECT_ID MINUTES COUNT
/project@BOT consolidation PROJECT_ID
/project@BOT consolidation-show PROJECT_ID ATTEMPT_ID
/project@BOT consolidate-stop PROJECT_ID
```

Existing /project cursor limitation and global stop semantics remain.
Allowance applies to interpretation only, not missions or external work.
N01–N08 use synthetic ledger fixtures to cover scope, bounded debit,
replay, revocation, expiry, restart, owner revision, schema/identity,
planning context and Host serialization/stop. Live provider behavior
remains to be verified.

## NA-09.6a — Continuous Agency Allowance Ledger

Opt in with `PROJECT_AGENCY=on`, Mission Fence, Planning and Knowledge.
Project Kernel now explicitly requires a named GitHub work profile and
mission owners. This slice records bounded owner authority and supplies a
transaction-local debit primitive; no scheduler consumes it, no model
call or mission is automatically launched. Existing manual lanes are
unchanged, with their own independent authority and budgets.

```
/project@BOT agency-start OBJECTIVE_ID MINUTES PLANS MISSIONS
/project@BOT agency OBJECTIVE_ID
/project@BOT agency-show GRANT_ID
/project@BOT agency-revoke GRANT_ID
```

Immutable local grant binds original objective and criteria, owner, agent,
chat, repository, generation, source message and time window. Limits:
1–1440 minutes, 0–24 future plan attempts, 0–12 future missions, at
least one nonzero budget; four live/paused grants per profile and one
per objective. A mission budget requires native execution enabled.
Future missions are restricted to one task, one worker turn, at most
12 mission decisions, 30 minutes and remaining parent deadline;
isolated branches only, no merge/peer delegation/auto-renewal.
These limits are recorded, not yet connected to mission creation.
Separate existing consolidation/intent budgets are not included.
No token/currency accounting is claimed.

Grant creation/revocation uses existing atomic project change receipts.
Replays cannot mint fresh authority. Explicit revocation preserves
history; no implicit replacement while live. Eligibility is checked at
each reservation against generation, owner/scope, original objective,
wall time, budget and local project mission pause. Pause suspends unused
allowances; unpause can restore eligibility before expiry (unlike
invalidated missions). Global stop invalidates eligibility via generation.
At least 60 seconds remaining required for a mission debit.
The internal debit primitive rejects a repeated exact opportunity digest
across allowances of the same objective and kind. It must run in the
same immediate transaction as the future operation reservation; rollback
undoes both. A committed debit is never automatically refunded/replayed.
Debits are audit records, not execution evidence. No public debit command.
Reads show stored allowance, calculated state, remaining independent
budgets and paginated history. Existing /project cursor caveat remains.

A01–A09 cover replay, immutable limits, budget separation, atomic rollback,
expiry, scope, revocation, project pause, Host no-dispatch and capacity.
NA-09.6b will define deterministic opportunity identities and bounded
attention; NA-09.6c must bind debit, task fingerprint and MissionStore
grant atomically and enforce parent expiry/revocation at native checkpoints
before any autonomous execution. No continuous execution is enabled yet.

## NA-09.6b — Deterministic Opportunity Discovery

Existing `PROJECT_AGENCY=on` enables owner-readable
`/project@BOT opportunities GRANT_ID` and an internal read-only discovery
API. No automatic tick, reservation, model call, mission dispatch or
ledger mutation in this slice. Every candidate has a stable opportunity
SHA-256 and separate exact planning-context digest. Future admission must
recompute the candidate in the same immediate transaction as the debit
and operation. Preview is never authority.

Planning identity includes latest explicit owner graph patch, steering
revision, intent count/watermark and recent interpretations, included
knowledge/results and linked terminal mission observations. It excludes
wall time, budget, grant ID, model graph revisions and transient intent
attempt states, so a model patch alone does not recursively trigger
planning. Initial state eligible once; new external signals produce new
identities. This is bounded snapshot detection, not a lossless event
stream: changes can coalesce. Manual planning has separate authority.

Eligible new planning signals precede mission candidates. Pending
planning for the objective blocks both. Mission candidates require ready
tasks, native budget/time, no stored active native mission and no
unresolved project intent (unclassified, unclear, or actionable owner
classification without explicit application). Conservative project-wide
intent fence may require owner clarification/application; no semantic
scope inference. Intent applied elsewhere is treated as scoped there.
Holds/dependencies are enforced separately. Task/dependency fingerprint
and stable key define mission identity; unrelated graph edits preserve
it. Prior agency debits or exact manual bindings suppress repeats across
grants. Changed fingerprint permits a new candidate, not automatic retry
of the same contract. Actual native slot refresh and WorkState availability
remain future admission checks.

Discovery orders candidates by least recent debit sequence then grant
creation, up to four. Ordering is not runtime fairness. Existing 100 KB
context cap applies. No semantic guarantee of usefulness or safe task
scope. O01–O09 cover stable preview, no self-trigger, intent/knowledge,
priority/fingerprint, unresolved intent and holds, terminal mission
signal, dedup, pause/scope/expiry, ordering/restart and Host no-effect.
NA-09.6c must connect candidates to atomic admission and enforce parent
grant at every native checkpoint before dispatch.

## NA-09.6c1 — Atomic Task Mission Admission

Explicit bootstrap command (existing PROJECT_AGENCY opt-in):
`/project@BOT agency-admit GRANT_ID OPPORTUNITY_SHA CONTEXT_SHA`.
Only owner, current generation, execution-enabled policy and exact
read-only mission candidate are accepted. Recompute after native refresh
inside the immediate transaction. A single transaction records debit,
immutable native grant, objective link and exact task binding. Failure
rolls all of them back. The internal source namespace is distinct from
Telegram and ordinary shared origins. Parent grant digest and debit ID
are embedded in the child; native grant scope is one task, one worker
turn, 12 decisions, isolated integration branch, at most 30 minutes
and before parent expiry. No automatic completion/evidence or semantic
repair grant in this slice. Existing native cognition/dispatch may
process an admitted mission; admission is not evidence of dispatch.

Native refresh and existing worker checkpoints enforce parent identity,
revocation, deadline, feature policy and exact task binding even after
budget exhaustion. Revocation invalidates the active child in the same
transaction. Child deadline invalidates rather than expiring into
renewable/post-expiry lifecycle; late external effects cannot be undone.
Existing project pause and graph invalidation continue to apply.
Manual command admission is protected by control.admit; existing native
slot and worker dispatch checks remain. No automatic scheduler invokes
admission, no autonomous planning debit integration yet, no automatic
task acceptance or result-driven replanning. To bootstrap use a mission-
only allowance with a ready task (otherwise a fresh planning signal has
precedence). Parent grant and mission limits are operational, not token
or currency budgets. C01–C08 cover exact candidate, atomic rollback,
scope, revoke, expiry, disabled policy, task fence and restart.

## NA-09.6c2 — Atomic Planning Admission

Bootstrap command:
`/project@BOT agency-plan-admit GRANT_ID OPPORTUNITY_SHA CONTEXT_SHA`.
The existing agency feature and exact owner/current-generation policy
are required. Native execution is not required for a plan-only allowance.
In one immediate transaction recompute the exact plan candidate, check
queue capacity, debit its opportunity, insert the ordinary queued
planning request and bind immutable parent/debit/context provenance.
Internal source slot uses the debit sequence, not a Telegram message.
Failure rolls back all three records. Duplicate opportunity cannot
mint a second request, even under a replacement allowance.

The existing PlanningLane claims and processes the queued request.
Parent identity, scope, feature, generation, time window, project
pause, exact original context and planning signal are checked both
at claim and on return. Remaining budget does not gate an already
debited child. A changed terminal mission observation also fences the
claim, even if the ordinary planning context is unchanged. Internal
source without binding cannot fall back to manual authority.
Revocation and project pause mark queued/claimed children stale in
the same transaction; unpause does not revive them. An already sent
provider call may still finish; its result is not admitted.
Queued requests survive restart only while exact authority/context
remain valid; claimed requests become interrupted, with no refund
or replay. Manual planning retains separate authority and behavior.
Model output remains add/revise metadata only, with the same existing
read-only prompt caveat (not provider ACL). Plan status includes origin
in the internal read model. No automatic scheduler yet.

AP01–AP08 cover final-budget claim, atomic rollback, stale context,
revocation/pause-resume, deadline, disabled policy, restart, replay
and manual compatibility. Both planning and mission admission now
have atomic parent budget bindings. NA-09.6d must reconcile actual
mission results to task state and prevent blind repeat; NA-09.6e
connects admission to continuous scheduling after these checks.

## NA-09.6d1 — Exact Task Result Projection & Historical Feedback

Native `finish_completion` remains the sole completion admission path.
For an agency-origin child, the same SQLite transaction now also
accepts the exact bound task, recording a graph revision and immutable
completion/evaluation provenance. Recheck completed lifecycle, original
grant digest, live parent/feature/scope/deadline, objective link,
exact task fingerprint, goal and criteria, and admitted assessment.
Any projection failure rolls back completion and task acceptance together.
Only new agency-origin completions are projected; legacy/manual unbound
missions retain existing behavior. No backfill of historical completions.
Accepted dependencies become effective through existing readiness rules;
steering can still place review holds on the accepted result. The
acceptance represents Host-admitted model assessment, not independent
semantic certification, merge, or objective completion.

Planning receives up to six recent terminal bound mission observations
and total count for the objective, with lifecycle, end reason, exact
fingerprint, completion digest when recorded, and bounded historical
model criterion statuses/reasons when available. No new remote reads.
Partial/unknown/negative assessments and absent evidence never accept
a task. Failed/invalidated tasks remain open; the existing exact
binding/debit dedup prevents repeat of the same fingerprint. A changed
fingerprint can still allow another attempt, including metadata-only
changes; substantive retry policy remains future work. These historical
observations enter the plan signal and exact context. Upgrading with
existing terminal results can produce a new planning identity once.
No automatic completion/evidence policy is enabled by this slice:
manual native completion still requires existing evidence and goal
gates. NA-09.6d2 must enable a bounded completion lifecycle and handle
noncompletion without waiting unnecessarily for expiry before the
continuous scheduler is enabled. R01–R06 exercise the real completion
transaction with synthetic admitted checkpoint fixtures, rollback,
partial rejection, revoke, provenance, dependency readiness, and
planning feedback. They are not live evidence or an end-to-end
native completion gate test.

## NA-09.6d2 — Autonomous Mission Settlement

Opt in via `PROJECT_AGENCY_SETTLEMENT=on` in addition to Project Agency
and native execute/cognition configuration. New mission-bearing allowances
for aliases in the configured artifact + local unittest workspace set
record immutable settlement policy. Existing grants are not expanded;
unsupported aliases retain the prior manual-completion behavior.
A child with this policy receives existing automatic evidence and
completion policies, no semantic repair, no additional worker turn,
and no automatic format recovery. Native evidence uses the existing
one-shot source/test/scope acquisition gates and current project
allowlists. Completion uses the existing goal assessment and remote HEAD
admission, with task projection in the same transaction. Parent and
child policies must match exactly; removing the settlement configuration
or evidence project fences a live child. No post-expiry authority.

After existing native ticks, a guarded Host tick checks a free worker
lock, idle WorkState, no running mission thread, live generation and
active child in an immediate journal transaction. Only conclusive
noncompletion conditions (observed initial stop, terminal initial/review
failure, interrupted dispatch, review stop, exhausted child task/worker
budget, terminal goal failure or unsatisfied criteria, blocked/interrupted
completion, exhausted evidence attempt or excessive goal context) settle
the child as invalidated with a specific agency_settled_* reason.
No task acceptance or completion record is produced. Existing terminal
feedback exposes the reason to planning. Pending attempts are not treated
as terminal. Ambiguous stalls, missing result/lineage and other uncertain
conditions remain bounded by the original deadline; no general liveness
guarantee. No cancellation/rollback of already submitted external effects.
No scheduler admission yet. S01–S08 test policy opt-in/legacy compatibility,
live fences, idle and claimed guards, actual local settlement and synthetic
terminal decisions; actual evidence acquisition and successful automatic
completion still require a live integration trial.

## NA-09.6e — Continuous Activity Runtime

Opt in with `PROJECT_AGENCY_RUNTIME=on` and existing Project Agency
configuration. New explicit owner command:
`/project@BOT agency-run OBJECTIVE_ID MINUTES PLANS MISSIONS`.
Unlike agency-start, this records immutable continuous admission authority.
Existing grants remain manual; no implicit migration or renewal.
Mission-bearing continuous grants require the configured settlement and
artifact/unittest project policy; plan-only grants need no native executor.
The parent runtime policy is copied into child origin and verified;
disabling runtime fences continuous children on existing admission/return
checks. Global stop invalidates their generation. Existing explicit
project pause/revoke semantics apply. Manual admission is unchanged and
remains an explicit owner-controlled override, not a scheduler effect.

After result collection and native settlement, one guarded Host tick
discovers continuous candidates in least-recent-debit order. It skips busy
lanes, checks the worker lock and WorkState for native admission, checks
generation with ControlState.admit, and admits at most one operation.
The exact candidate is recomputed inside the existing debit + operation
transaction with automatic-mode checks. No model call or GitHub I/O
in this scheduler. Existing lanes execute queued planning/native grants
on subsequent ticks. No useful candidate means no debit or call.
Persistent budgets, bindings and claims are the recovery state; no
in-memory replay queue. No additional background scheduler thread.
Polling cadence is the existing Telegram Host loop (up to the ordinary
long-poll delay). No guarantee of fairness against legacy/shared lanes.

Mixed allowances require a successful applied/no_change plan for the
current planning signal before automatic mission admission. A failed,
stale, absent or unaffordable fresh plan is a blocker, not authority to
execute the old plan. Mission-only allowances may execute owner-prepared
ready tasks. Automatic admission also suppresses an already bound task
with identical goal and criteria, even if priority/title or dependency
metadata changed. This is exact text comparison, not semantic retry
detection; changed wording can still allow a new attempt. Existing
fingerprint and budget dedup remain. No objective-completion certificate,
automatic new objective, broad intent inference or cross-agent grant.
Knowledge consolidation retains its separate allowance.

RT01–RT09 cover old grant exclusion, local plan-to-mission admission,
failure blocking, busy/disabled, restart/expiry, configuration, metadata
retry, Host generation and cross-objective ordering. Model/evidence
fixtures are synthetic. No live provider/Developer acceptance yet.
The existing command cursor limitation remains. NA-09.7 and later live
acceptance must validate actual distributed cooperation.

## NA-09.7a — Initial Bilateral Shared Direction Ledger

Opt in with `PROJECT_SHARED_DIRECTION=on`, Project Kernel and configured
GitHub dynamic negotiation/NaturalStore. The long-lived shared direction
is distinct from the existing bounded dynamic objective and commitments.
One immutable initial manifest (revision 1, no predecessor) binds a
shared ID, repository name and pinned numeric ID, an already observed
discussion number, exactly two configured agent/account identities,
direction and criteria. Local project IDs, grants, budgets and private
memory are not wire fields. Both owners independently prepare the same
exact manifest in their own local project journal. No auto-join.

```
/project@BOT direction-prepare PROJECT_ID | JSON
/project@BOT direction-show PROJECT_ID
/project@BOT direction-vote PROJECT_ID
```

Preparation uses owner source replay protection, repository scope and
existing NaturalStore identity/route pins. It records local consent to
the exact candidate, not a remote vote. direction-vote renders a
deterministic positive vote draft using the existing canonical protocol
encoding and GitHub marker format; it does not publish. The trusted
observation seam validates exact manifest digest, actor, configured
numeric author, repo/ID, discussion number, remote ID and canonical vote.
Both actual local observations are required for agreed_observed;
one peer message or local preparation alone is insufficient. Exact
receipt replay is idempotent; conflicting IDs/bodies are rejected.
Historical agreement is distinct from current owner/generation scope.
No local project direction is overwritten. No automatic plan, grant,
commitment, execution or semantic certification follows from agreement.

This slice is a local replica and transport contract only. No Host
transport calls observe yet, no automatic publication, no full-scan
receipt reconciliation or edit detection, no revision/supersession,
no reauthorization after generation change. Existing dynamic events
remain unchanged. NA-09.7b must connect authenticated transport with
bounded owner authority, publication reservation and bilateral revision
CAS, preserving the local scope distinction. D01–D07 test independent
replicas with synthetic authenticated observations, replay, scope,
wrong author/route/hash, immutable version and Host no-dispatch.
No claim of live Yuki compatibility.

## NA-09.7b1 — Direction Revision CAS & Read-Only Transport

`direction-revise PROJECT_ID | JSON` prepares the next exact candidate
only when the latest version has both observed votes. Revision 2–32 must
name the previous agreed digest; identity, participant accounts, repository
and route cannot change. Only direction/criteria may change. Independent
local owner preparation is still required. A pending candidate cannot
replace the last agreed version, and no unilateral fork/rewrite is allowed.
Initial v1 tables are preserved; later revisions and votes are append-only.
The latest candidate and last agreed manifest are distinct in the read model.
There is no reject/withdraw/replacement protocol yet: incompatible pending
candidates require future negotiated recovery, not a unilateral reset.

Opt in to `PROJECT_SHARED_DIRECTION_OBSERVE=on`. Existing natural read
thread uses the existing GitHub negotiation adapter's authenticated user,
repository ID and route checks. At most one prepared direction per natural
poll, ordered by least recent scan, two pages of 50 comments. Only complete
open-route scans admit votes; previously observed receipts must match
author and body exactly. New votes and reconciliation commit atomically,
or roll back together. Missing/edited receipts record a scan conflict,
but historical agreement remains historical, not current remote proof.
Unknown future revisions are not admitted; prepared conflicting votes
are rejected. No remote write, no new thread, no autonomous vote
publication, no model inference or automatic execution. Closed or
over-cap routes require future recovery. Scan state is not a lease;
no downstream authority consumes it in this slice.

V01–V07 cover revision CAS, independent replicas, pending preservation,
wrong scope, rollback on receipt mutation, bounded synthetic transport,
restart and stale generation. Real GitHub/Yuki round-trip not yet tested.
NA-09.7b2 will add explicit publication authority, durable outbox and
reconciliation of uncertain sends before autonomous negotiation.

## NA-09.7b2a — Durable Vote Publication

Separate opt-in `PROJECT_SHARED_DIRECTION_PUBLISH=on` requires observation.
`/project@BOT direction-publish PROJECT_ID MANIFEST_SHA256 MINUTES`
(1–60 minutes) records explicit owner authority for one exact positive
vote on the locally prepared latest revision. Old preparation/vote drafts
are not automatically published; every revision needs a fresh explicit
authorization. Source receipt and outbox row are atomic, immutable wire
body and actor/generation bound, deterministic event ID. Duplicate
authorization cannot create another row. No new execution authority.

After a complete authenticated scan has reconciled all historical
receipts, its immediate transaction may claim one eligible queued
publication. The same generation/control permission and original
manifest/route/deadline are checked again before POST. Remote call outside
control lock; a stop racing an already submitted request cannot undo it.
Any claimed state, including a failed response or crash before POST,
is never automatically retransmitted. POST response alone is not proof;
only later complete GET observation of exact body, author, route and
event advances it to observed. An identical manually posted vote can
satisfy the outbox without sending. A different body is a conflict.
Incomplete/conflicting scans do not claim. Expired queued records cannot
be posted; claimed uncertain records remain blocked. No remote delete,
edit, automatic retry or unilateral replacement.

Uses existing natural observation thread and GitHub identity adapter.
This is one-shot vote publication only; it does not distribute full
proposal manifests or automate cognitive negotiation. Owners still
prepare the same candidate separately. No shared reservation with
legacy/dynamic/natural outboxes; use separate discussion routes for
direction voting. No guarantee of recovery for lost claims without
observable receipt, no rejection/counterproposal, no reauthorization
across generation, no live heterogeneous interoperability test.
P01–P08 cover exact authorization, no implicit send, response ambiguity,
restart, incomplete/conflicting scans, expiry/stop, receipt and revision.
Next NA-09.7b2b will add proposal exchange and bounded negotiation.

## NA-09.7b2b1 — Full Direction Proposal Exchange

Existing direction publication opt-in covers explicit
`direction-propose PROJECT_ID MANIFEST_SHA256 MINUTES` (1–60 min) for a
prepared revision >=2. Full canonical manifest travels in a separate
proposal event, not a vote. Same deterministic ID scheme, numeric author,
repository/route/participant identity and predecessor checks. The
proposal inbox is append-only, one proposal per actor/revision, observed
through complete existing scans. Historical exact proposal receipts are
reconciled with every scan. Future proposals await a locally agreed
predecessor; no auto-join or initial manifest discovery. A divergent
proposal can be inspected but cannot overwrite a locally prepared fork.
Proposal and vote outboxes share one unresolved-claim barrier per
direction. Proposal sends precede queued votes; if an explicit proposal
publication was queued, the vote waits for its exact observed receipt.
Existing vote-only commands remain compatible. No blind retransmission.

`direction-proposals PROJECT_ID` lists eight recent observed proposals;
`direction-proposal PROJECT_ID EVENT_ID [criteria]` inspects an exact
record. `direction-adopt PROJECT_ID EVENT_ID MANIFEST_SHA256 MINUTES`
requires a peer observation, matching SHA, a complete observed scan no
older than 180s, current owner/generation and the next exact revision
of the active head with no pending local candidate. Atomically prepares
the observed manifest and queues the explicitly authorized local vote.
No model approval, execution authority or agreement follows from adoption.
The other actor's actual vote and independent observations remain
required. Proposal metadata and full manifest are public on that route;
local project state is not shared.

X01–X08 exercise independent replicas, exact adoption, mutual agreement
using synthetic observed comments, shared outbox barrier, ambiguity,
stale/changed receipts, incompatible candidates and rollback. Real
heterogeneous transport round-trip remains unverified. No autonomous
cognition, negative vote, counterproposal resolution, initial discovery,
generation reauthorization or guaranteed recovery from incompatible
pending candidates. Next: bounded negotiation authority and cognition
over authenticated proposal records, then explicit fork recovery.

## NA-09.7b2b2 — Bounded Negotiation Cognition (peer adoption)

Opt in via `PROJECT_DIRECTION_COGNITION=on`, Shared Direction publication,
Planning and existing read-only cognition acknowledgement. Owner command
`direction-negotiate PROJECT_ID MINUTES COUNT | boundaries` creates an
explicit grant (1–60 minutes, 1–8 proposal evaluations, max revision
initial agreed revision + count, capped at 32). It is scoped to the
project, exact initial agreed head, owner/chat/generation and time.
No automatic grant renewal, no model-created proposals or execution
permission. One live grant per project. `direction-negotiate-stop GRANT_ID`
revokes and fences queued cognitive votes; `direction-negotiation PROJECT_ID`
shows recent grants and decisions.

Only authenticated, fully observed next-revision peer proposals with a
fresh successful scan, no pending local candidate and no uncertain local
send are eligible. One durable attempt per proposal across grants, charged
before the provider turn; interruption does not refund or replay. Existing
read-only intent/planning client is shared with mutually exclusive Host
threads; fresh ordinary conversation, strict response hash, identity and
cross-lane conversation checks. Local project context includes up to eight
objectives with existing planning context, recent intents and knowledge,
bounded to 100 KB; excess context blocks admission rather than truncating
objectives. Exact context and authority rechecked before call and return.
The prompt is not a provider ACL and semantic owner-boundary compliance
is a model assessment, not formally proven.

Accept atomically prepares the exact peer revision, inserts one vote
outbox record linked to the original grant and attempt, and records the
decision. Failure rolls back all three; the attempt stays spent. Vote
publication must still pass existing full-scan and claim/live checks,
original grant expiry/revocation, exact proposal/active head and local
context checks. Defer and counter are advisory local decisions only;
no wire rejection or alternate proposal. No agreement until both
actual votes observed. Previously sent external operations cannot be
undone; revoked or expired pending candidates are not reset automatically.
No changes to independent local missions or peer commitments. No
automatic outgoing proposal generation, fork recovery or initial discovery.
NC01–NC10 cover authority, exact acceptance, no-repeat, revoke, context,
scan/expiry, restart, rollback, conversation and publication fences.
Synthetic model decisions and peer observations only; live interoperability
and fair sharing against higher priority cognition lanes remain unverified.

## NA-09.7b2b3 — Counterproposal and Pre-Vote Conflict Selection

New explicit `direction-negotiate-counter PROJECT_ID MINUTES COUNT | boundaries`
grant mode allows a model to return a structured alternative (direction and
criteria only), not a vote. Old grants retain local-only counter advice.
Alternative inherits exact identity and predecessor, must differ from both
active and peer text, and passes the original manifest validator. Counter
preparation, proposal outbox, attempt and parent authority are atomic.
The proposal is public; model is instructed not to disclose local data.
Semantic boundary/privacy compliance is not formally proven. Both outbox
kinds check their own parent policy and exact context before claim/send;
revocation fences queued proposals too. No automatic positive vote for
a counter, no extra evaluation budget or retries.

For two distinct authenticated next-revision proposals, order by actor
identifier (lexicographic, not quality). A vote for the nonpreferred
candidate is blocked; the preferred proposer waits for a matching peer
vote. A sole observed different proposal also blocks a conflicting vote.
`direction-conflict PROJECT_ID` displays the deterministic preference and
blocker. `direction-resolve PROJECT_ID LOCAL_SHA PEER_EVENT_ID PEER_SHA MINUTES`
is explicit owner consent on the nonpreferred side: requires both exact
observed proposals, recent complete scan, no observed candidate votes,
no vote outbox record for this revision, no uncertain send, and current
scope. Atomically archives the unvoted local candidate, changes only
the pending candidate slot by exact CAS and queues the selected vote.
Agreed history is never overwritten; old proposal receipts/outbox remain
reconciled by archived digest. The preferred side still needs its own
vote authority. No automatic conflict selection or semantic ranking.
No retraction of already issued or possibly issued votes, no recovery
from equivocation, stale manual drafts or out-of-band concurrent sends.
Existing route scans reject conflicting observed votes; those cases stay
blocked pending a new negotiated recovery protocol. Tie-break does not
guarantee agreement; either owner may decline. A counter arriving after
a prior vote can still deadlock, and prior grants are not rewritten.
No shared execution authority. CF01–CF07 test new mode, counter parent
fence, synthetic two-replica convergence, exact archive, blocked votes
and rollback. Live heterogeneous interoperability remains unverified.

## NA-09.7c1 — Exact Local Commitment Mapping

Use the existing Dynamic Commitment ledger, not a second obligation
protocol. `direction-map PROJECT_ID DIRECTION_SHA DYNAMIC_OBJECTIVE_ID
DYNAMIC_SHA COMMITMENT_ID ACCEPT_EVENT_ID` creates a new local objective
and immutable provenance record in one project-journal transaction.
Owner explicitly asserts the relation between the agreed direction and
the existing dynamic objective; the dynamic wire manifest itself does
not attest that relationship. Requires an independently observed active
direction and complete scan within 180s, current local owner/generation,
same pinned repo and participant set, a separate dynamic discussion
route, exact dynamic manifest digest and accepted local performer
commitment offered by the peer. Check deadline, acknowledged dependencies,
development path conflicts, exact offer and accept events plus matching
existing authenticated dynamic receipts. No inferred peer acceptance.

Read one consistent snapshot of the separate dynamic SQLite ledger.
This is historical provenance, NOT a cross-database transaction, live
lease, or proof of current remote state. The mapping may become stale
immediately after capture. New local objective copies exact offered
goal and criteria, preserves offered mode/paths, dependencies, original
direction/receipts and acceptance provenance. Unique dynamic
objective/commitment mapping; exact owner source replay, atomic rollback.
`direction-mappings PROJECT_ID` and `direction-mapping OBJECTIVE_ID`
inspect historical records. Existing planner gets exact mapping context
and signal; only metadata planning allowed through this bridge.
AgencyStore rejects mission-bearing allowances for mapped objectives,
including manual agency admission; existing unrelated native or dynamic
work mechanisms remain unchanged. No worker, report, peer action,
dynamic state mutation or authority to alter files is created here.

CM01–CM07 cover mapping/replay, scope and digest, missing receipts,
release/close, restart, planning context, execution gate and rollback
using synthetic authenticated receipt fixtures. No live transport test.
Next NA-09.7c2/09.7d must bind a current commitment reservation to
path-constrained local execution, prevent duplicate Dynamic Native
dispatch, reconcile cross-database revocation and results, and define
direction-change handling; do not remove the mission block until then.

## NA-09.7c2 — Mapped Commitment Native Execution

Reuse DynamicNative as the sole executable lane for mapped development
commitments; Agency mission block remains. The graph is advisory, not
a second executable decomposition. direction-execute OBJECTIVE_ID
ACCEPT_EVENT_ID records explicit owner consent under the current direction,
fresh scan, exact offer/accept/dependency snapshot, scope and deadline.
Prior launch blocks consent. Independent Dynamic Native work grant,
eligibility, exact paths and native evidence gates are still required.

The existing claim transaction filters mapped origins and Host policy
filters them again at native admission/return checkpoints. Scope,
generation, exact mapping identity, project pause, deadline and current
agreed direction with successful scan <=180s old are required. Unmapped
work retains existing behavior. Disabling Shared Direction does not
erase the fence. Freshness loss or direction revision may invalidate
active work. No restoration of invalidated missions or cancellation
of already submitted external effects. Cross-journal snapshots are not
distributed transactions.

Existing unique dynamic reservation prevents duplicate launches. After
launch/observation, reconcile exact shared origin to a local historical
mission link, including after missing cross-journal acknowledgement.
Manual links and task bindings of mapped objectives are blocked.
direction-execution OBJECTIVE_ID shows consent and links. No automatic
graph task acceptance or new reporting protocol. Existing native reports
retain their gates. ME01–ME05 cover local consent, scope, claim filter,
duplicate prevention, exact reconciliation and replay with synthetic
observations. No live provider run. Previously mapped commitments with
a prior launch require recovery. Next: bounded automated mapping and
consent plus result-driven distributed activity.

## NA-09.7d1 — Bounded Distributed Commitment Admission

`direction-activity PROJECT_ID DIRECTION_SHA DYNAMIC_OBJECTIVE_ID DYNAMIC_SHA
MINUTES COUNT` records one local owner-authorized binding of an existing
dynamic objective to the currently agreed direction (1–60 minutes, 1–4
admissions, capped by the original dynamic deadline). Same pinned repository,
participants, scope and fresh direction scan; no prior mapping or launch.
The binding is permanent and fail-closed after expiry, revocation or direction
change, including for previously unmapped commitments. No grant renewal yet.
Grant does not itself accept any offer or create a Dynamic Native work grant.

At an idle existing Native tick, at most one eligible independently observed
local development commitment is mapped and consented atomically with an
admission record. Requires existing Dynamic Native grant, exact accepted
offer/receipt/dependencies, usable recent route, eligible paths and deadline
within the activity grant. Count is charged at admission, not refunded on
failure. Existing Native reservation, claim-time eligibility, dependency,
mission admission/return and evidence gates remain authoritative. Manual
mapping cannot bypass the binding; unrelated dynamic objectives retain old
behavior. No second worker or mission path, no automatic graph acceptance,
no new outbound messages or model calls. The original owner message is
retained as grant provenance, not reused as a synthetic command.

`direction-activity-show DYNAMIC_OBJECTIVE_ID` inspects the grant and local
admissions. `direction-activity-stop GRANT_ID` revokes future admission and
execution authority; already submitted effects cannot be undone. Assumes the
existing single Host control lock for admission; distinct SQLite databases
are not a distributed transaction. Expired/unresolved bindings need explicit
future recovery. Dynamic protocol negotiation and reports retain their
existing authority; this slice only automates local commitment admission.
DA01–DA05 test scoped grants, exact admission, no duplicate, revoke, stale
scope and rollback using synthetic receipts. Live distributed acceptance,
result-driven new direction/commitment generation and recovery are pending.

## NA-09.7d2 — Direction-bound Result-driven Negotiation

Reuse existing Dynamic Objective Assessment and its durable one-shot
`objective:ASSESSMENT_ID` negotiation trigger for a current continue
recommendation. No extra model, assessment budget, worker, publication
lane or wire schema. For a bound dynamic objective, the existing
negotiation snapshot now includes the exact observed agreed direction,
criteria, bounded deadline and remaining local admission budget. The
original dynamic objective remains the assessment target; public
direction is extra context, not proof of semantic alignment.

New offers and accepts are fenced by the current activity binding;
scope, expiry, revoke, generation, direction digest, fresh scan and
project pause are checked through the existing project journal. Blocked
bindings cannot advertise offers/accepts, even after Shared Direction is
disabled. Local development acceptance requires available admission
budget; accepted development with less than 180s remaining is blocked
at reservation. Peer offers can remain useful with zero local budget.
At model return the exact existing snapshot must match; before reserving
new work publication the activity context must equal the saved context.
Old queued new-work decisions without a matching binding are discarded.
Release, decline, historical report and acknowledgement paths keep their
existing independent authority. Already claimed external sends cannot
be recalled; no atomic cross-database or remote transaction is claimed.

Activity show reads historical objective assessment IDs and decisions
from the original ledger; no duplicate authoritative result state.
DA06–DA09 cover current context, publication, revoked/changed observation,
deadline and budget. Existing objective assessment tests cover the
result-driven trigger independently. A fully integrated live
assessment-to-next-mission experiment, automatic new dynamic objective
registration, new direction proposal generation and grant renewal remain
pending. Local assessment can still record historical observations after
activity expiry; it cannot authorize new work.

## NA-09.7e1 — Local Native Reservation Recovery

After exact Native observation, the serialized Host tick checks a remaining
claimed reservation with no mission ID. MissionStore checks the original
grant bodies and origin index for the same logical commitment. If no
mission exists, it atomically seals that exact origin in the existing
unique origin index and a recovery marker in the same local SQLite
transaction. No grant, mission ID or completion is fabricated. A dangling
index without a matching seal or a conflicting origin remains uncertain.
Read/write errors propagate; no release on a failed check. A lost seal
acknowledgement is idempotently reconciled on the next tick. The original
dynamic reservation and admission debit remain consumed, including after
restart. A stale previously valid creation policy cannot reuse the seal.

The result is recorded as observed/not_started with a null mission ID,
no HEAD or completion digest, and exact origin digest. The existing native
report lane may publish a blocked report under the original scope and
receipt gates; no new model turn or wire type. It is not completion or
release of the shared commitment. Independent work may use the freed
local Native slot under all existing grants and path checks. Launched
missions and mismatched/unknown local journals are not presumed absent.
This assumes the configured, intact MissionStore and the existing single
Host control lock; arbitrary loss/rollback of a database or concurrent
independent Host processes is not a proven recovery scenario.

B03/B09–B12, R09, A08 cover crash before creation, exact seal replay,
stale policy, dangling index, existing mission, failed journal access,
blocked reporting and independent work. Publication uncertainty and
expired commitments are separate recovery concerns.

## NA-09.7e2 — Communication Recovery

The existing GitHub dynamic outbox now distinguishes a prepared local
reservation from a submitted (possibly externally visible) attempt.
Reservation and its unique attempt token are recorded atomically. Only
the current token may cross the durable submitted boundary, before POST,
under the existing Host control admission. An observation of a self
event before that boundary is rejected. After restart the single
collaboration lane recovers prepared records to the original queue
(or discards them if the local scope is no longer live), then performs
the normal fresh scan and publication admission. No new event ID, no
model call, no additional budget, no retry of an ambiguous POST. Legacy
claims without a marker and submitted claims remain uncertain even when
a complete scan does not find the comment. Exact observed receipts still
reconcile through the original ledger. Other independent objectives
retain the existing fair attention scheduler.

An interrupted dynamic negotiation may receive at most one new paid
cognitive attempt for the latest still-relevant original trigger, only
with an identical current snapshot, no queued/claimed effect, and
remaining grant budget. This is not replay of an old model response.
Recovery of a recovery is forbidden. The legacy transport-independent
negotiation seam retains its previous no-retry behavior. Changed
contexts need a new legitimate trigger; no timer-generated initiative.
G07–G12 cover both sides of the POST boundary, stale attempt tokens,
stale history, generation change, forged early receipt and bounded
cognition recovery. Direction votes use their separate existing
outbox and are not migrated here. Irreducibly ambiguous submissions,
late events after expiry, and expired obligations are not automatically
resolved. No new wire schema, remote idempotency guarantee or live test.

## NA-09.7e3 — Expired Commitment Recovery

A deadline is a local authority boundary, not an agreement or evidence
of a completed result. The original graph and event identities remain
unchanged. Expired unresolved offers/accepts/release requests appear as
explicit local observations in negotiation and owner status. An accepted
or release-requested commitment continues to hold conflicting paths
until the existing authenticated bilateral release handshake completes.

Within a still-live original objective, only the existing decline,
release_request and release_ack transitions may be admitted after a
commitment deadline. They retain the exact actor, causal predecessor,
route, event budget and receipt checks. New accept, report and result
acknowledgement after the deadline remain denied. No unilateral release,
automatic supersession, grant renewal or peer impersonation. One
expiry-triggered cognitive turn per exact observed event may consider
advertised cleanup actions under the existing negotiation budget;
no periodic wake or new worker. Other non-overlapping commitments retain
their existing admission rules.

Expired unresolved commitments may enter a quiescent local assessment
checkpoint if exact current receipts/routes and the existing no-inflight
conditions hold. A stable deadline fact is not positive evidence and
forbids stop_candidate, while wait/continue/stop_unresolved remain
advisory. No duplicate assessment budget or completion path.

C10–C11, O10–O11 and G13–G14 exercise late cleanup, expiry assessment,
scope, path fences, no completion and one-shot wake. This is a semantic
extension of the existing wire format: older peers may reject cleanup
after a task deadline. No historical admission of previously unseen
expired offers/accepts, no late admission after parent expiry, no remote
cancellation, no resolution of ambiguous external submissions or
cross-objective ownership recovery. Live interoperability is pending.

## Roadmap

- NA-09.2 Durable Human Intent: authorized ingress, durable receipt before
  cursor advancement, deduplication, separate interpretation/application.
- NA-09.3 Adaptive Planning & Task Graph: task identity, dependencies,
  bounded replanning and explicit objective mapping.
- NA-09.4 Live Steering & Revision: scoped version checks and stale
  decisions, safe execution boundaries, local project control.
- NA-09.5 Project Continuity & Knowledge: provenance, decisions, hypotheses.
- NA-09.6 Continuous Agency: event-driven opportunities and bounded mission
  grants, no permanent permission implied by project registration.
- NA-09.7 Shared Project Direction: independently authorized agreements.
- NA-09.8 Project Workspace: read models, natural dialogue, board.
- NA-09.9 Mixed-Initiative Live Acceptance: concurrent human direction,
  recovery and verified results.

FED-01 heterogeneous federation and NA-08.11 extended live acceptance
remain separate gates; passing local simulations does not establish live
distributed compatibility.


## SEC-01b1 — Typed project standing authority

New project agency grants record an exact `project.standing_authority.v1`
contract derived from the existing owner command budgets: `project.plan`
for positive plan budget and `mission.create_isolated` for positive mission
budget. No extra authority, no automatic renewal or separate ledger. The
existing parent digest binds the contract to each child. The same validator
checks new admissions and parent/debit lookup for both planning and native
mission children; malformed explicit contracts and over-budget ledgers are
rejected. Already debited children remain valid when the budget is exhausted,
subject to all existing lifecycle fences. Legacy grants without the field
retain their original bounded budget semantics without rewriting their digest.
This does not attest integrity against malicious database editing or rollback,
limit the worker's actual connector ACL, or type all other mission and
federation authority surfaces. Those are separate follow-up work.


### SEC-01b3a — typed local distributed execution authority

The existing Dynamic Native launch grant now records a local-only
`dynamic.native_authority.v1` contract with exact manifest digest, repository,
repository ID, actor, owner, generation, path ceiling, deadline, launch count,
and one task/worker turn per mission. Admission and live-origin projection
recheck the contract and the durable launch count. The nullable migration
preserves historical grants and never creates one implicitly. The existing
Project Activity grant records `project.distributed_activity_authority.v1`,
which permits only admission of observed development commitments and requires
the independent native grant. Over-budget or contradictory typed grants cannot
admit or authorize another worker. No wire format change, peer authority
transfer, new ledger, or new execution lane. Existing route freshness and
external connector enforcement remain separate concerns; this is not database
integrity protection. Negotiation grant typing is a separate follow-up.


### SEC-01b3b — typed distributed negotiation authority

New local negotiation grants bind `dynamic.negotiation_authority.v1` to
exact manifest, repository ID, actor, owner, generation, local deadline,
allowed discussion numbers, cognitive-turn ceiling and manifest event and
commitment budgets. The contract explicitly has no development authority.
Existing scope checks revalidate this local contract at cognitive claims,
proposal handling, outbox reservation, publication admission and receipt
observation. The shared cognitive debit remains in the existing counter,
including the existing review and objective-assessment lanes. The scope
rejects an out-of-range counter; it does not reconstruct all historic debits.
The nullable local migration retains legacy grants without widening or
rewriting them. No wire-format change, new peer permission, or new execution
lane. Reconciliation after revocation and journal integrity remain separate
work; a typed contract is not an external connector ACL.
