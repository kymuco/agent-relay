# Dynamic Commitments v1 — NA-08.14.1

Status: executable local contract, transport and runtime integration pending.

The contract is separate from collaboration.v1 and from natural dialogue.
One explicitly registered objective has a stable ID, numeric repository
identity, participant set, criteria, path ceiling, deadline and fixed
commitment/event budgets. Each replica requires its own local owner grant;
matching text or a peer event cannot establish it. No automatic discovery
or creation of Issues. Discussion location is not an objective identifier.

A commitment is an immutable offer with proposer, performer, mode (analysis,
review or development), goal, criteria, paths, earlier dependency IDs and
deadline. Self-assignment is legal; there need not be one task per agent.
Declined or mutually released obligations can be superseded by a new offer
with a new ID. Accepted offers are never edited. Dependencies only point
to already observed immutable offers, preventing cycles by construction.

| Current | Actor | Event | Next |
|---|---|---|---|
| none | proposer | offer | offered |
| offered | performer | accept / decline | accepted / declined |
| accepted | performer | report | reported |
| reported (completed claim) | proposer | acknowledge | acknowledged |
| accepted / reported | performer | release_request | release_requested |
| release_requested | proposer | release_ack | released |

Report identity for a completed claim requires an evidence digest; development
also requires a head SHA. Acknowledgement records agreement to a report, not
proof of its correctness. No objective completion or execution permission
follows. An accepted commitment with unacknowledged dependencies or overlapping
active write paths is not a ready candidate. Overlap is advisory, not a lock
or a distributed scheduler. A local stop/generation or expiry cannot cancel
a remote operation; the replica refuses new admissions outside its grant.

The Host-facing apply API receives authenticated numeric author/repository
observations separately from event data. It validates the objective digest,
role, causal predecessor, scope and immutable event ID. Missing dependencies
or predecessors can be retried by an adapter when observations arrive; no
event is consumed on rejection. Identical admitted events deduplicate across
restart. Divergent reuse of an ID is rejected. The ledger is a local SQLite
replica with fixed account map, not a consensus protocol, signature scheme or
transport. Concurrent offers that compete for the final slot can diverge at
different replicas; convergence under contention requires a future allocation
protocol. Local grant differences can also produce different projections.

```powershell
python -m unittest discover -s tests -p "test_collaboration_commitments.py" -v
```

C01–C09 test two independent replicas, arbitrary roles and multiple
obligations, dependency gating, decline and supersession, spoofing, causal
identity, restart, release, conflict, unknown result, exact result identity, generation fencing and parent quotas.
No existing runtime configuration or v1 session is changed. Next: define
separate authenticated event transport/outbox and cognitive admission;
then map accepted development commitments to narrower native grants with
real budget and evidence binding. Do not enable worker launches from this
projection.

## NA-08.14.2a — negotiation adapter

The first CI exposed a SQL insert arity error in the new event ledger.
The event insert now names six columns and binds all six values. The
transition is factored into a transaction-owned internal method so an
outbox decision can preview real admission using a rolled-back savepoint.

A separately enabled local objective grants up to 24 model turns and
explicit existing discussion numbers. The initial decision and relevant
peer commitment events can wake cognition; own events never wake it.
Model may wait, offer, accept, decline, request release or acknowledge
release. It cannot report completion or execute code. The Host constructs
event IDs, objective digest and causal predecessors. A reply to an existing
obligation stays on the predecessor's observed discussion. Initial offers
choose an advertised route; actual route content is not supplied yet.
No new Issues or automatic cross-posting.

The adapter renders readable text with a canonical base64 event in an
HTML comment using the separate agentrelay-v2 marker. This is public data,
not authentication. Ordinary text alone does not create a commitment.
Trusted transport observation must supply author ID, repository ID,
route, remote comment ID and exact body. Local outbound messages are
durably queued, reserved once and advance the ledger only when observed.
Lost replies are not replayed; exact authored observation can reconcile.
The turn, reservation, ledger admission and receipt use the same local
SQLite database. No global consensus, cross-replica quota allocation,
live GitHub adapter, actual CWA runtime wiring, natural discussion context
or native mission bridge is included. Events after local expiry/revocation
are not admitted, even if an old publication occurred. Missing causal
observations require adapter retry of admission, not publication.

Run `python -m unittest discover -s tests -p "test_collaboration_commitment_negotiation.py" -v`.
Q01–Q09 exercise separate replicas, ordinary prose separation, role and
route checks, decline/counteroffer, lost receipt, stop, restart and causal
delivery. These are controlled model/transport observations, not a live
collaboration claim. Next connect the existing repository observation
layer to formal envelope reception and exact outgoing receipt verification;
supply bounded discussion context, owner configuration and contention
policy before enabling actual model/transport calls in AgentRelay.

## NA-08.14.2b — GitHub negotiation pilot

Opt in with COLLABORATION_DYNAMIC_NEGOTIATION=on and existing natural dialogue
configuration. Each owner explicitly registers the same immutable manifest
from section 1, plus local routes and turn_limit:
`/colab@BOT dynamic-register {"manifest":{...},"routes":[3,4],"turn_limit":8}`.
The repository numeric identity must already be observed by NaturalStore.
One active objective per local pilot. Routes must not overlap configured
legacy v1 threads (different outbox database). Ordinary natural and project
publication share the uncertain dynamic route barrier in the natural SQLite
database. No automatic joining, Issue creation or execution.
`dynamic-status` and `dynamic-end <id>` inspect/close local authority.

The serial collaboration lane runs bounded authenticated per-route scans
at most every 30 seconds, checks repository and comment identity, admits
formal events using actual author and comment IDs, and advertises bounded
visible discussion context to cognition. The v2 marker stays separate from
v1 and natural triggers. A complete scan (at most 100 comments) is required
for new actions; incomplete or unresolved routes are not advertised.
Context and full bounded history digest are rechecked before publication.
Reservation precedes one POST; lost receipts reconcile through later reads.
No atomic remote read/POST or guarantee against human edits in that gap.
Closed, expired or revoked objectives do not admit late receipts.
Large threads need a future cursor/backfill strategy. Local objective
registration and enabling are idempotent separate transactions. Neither
an accepted commitment nor a transport receipt launches work.

G01–G06 exercise actual adapter and two independent local stores with fake
GET/POST and CWA responses: ordinary PR context, offer/accept, lost response
and restart, per-surface uncertainty, incomplete history, legacy route
exclusion, stale context, removed marker and stop. Existing admitted
receipts are compared to each bounded scan, without treating absent
comments as proof of deletion. New reservations fail closed on discrepancies.
Run `python -m unittest discover -s tests -p "test_collaboration_commitment_github.py" -v`.
No live GitHub or CWA verification yet; current pilot still requires owners
to register a common objective and a small route set explicitly.

## NA-08.14.3a — local native execution bridge

Explicit opt-in `COLLABORATION_DYNAMIC_NATIVE=on` requires dynamic negotiation
and native execution. Owner additionally grants `/colab@BOT dynamic-work
<objective_id> <launches>` (1..4, immutable, no reset). Each reserved launch
uses existing NA-07 one-task / one-worker / twelve-decision autonomous grant,
exact paths (at most four), one isolated branch and a two-minute deadline tail.
No default merge. Local development obligations only; analysis/review execution
and report transport are not yet enabled. Parent objective budget is independent
of natural dialogue and negotiation. No remote acceptance automatically grants
development authority.

Claim requires exact local accepted receipt, fresh usable discussion, current
local owner/generation/deadline, no overlapping active commitment, local
development performer and dependency acknowledgement backed by matching local
native completion. Remote reports alone cannot unblock work. Durable reservation
precedes crossing databases. No second launch for the same commitment; even an
interrupted launch without a native record remains uncertain. One local lane,
including uncertain launch; no automatic resolution of absent records.
Exact typed origin (objective/offer/accept event/actor/paths/deadline/repo) is
stored in existing MissionStore origin registry, with distinct dynamic tag.
MissionPolicy permits only current exact claimed/launched origins, so closing
objective, changed commitment, conflict, expiry, stop or disabling bridge
invalidates new native effects at subsequent policy checks. In-flight work
cannot be recalled. No atomic cross-store or remote state transaction.
Native terminal results are local observations; completed requires exact
recorded HEAD and completion digest. Not a shared report or objective completion.
No automatic integration across commitments. Next: evidence-bound reporting and
verification, then dependency admission across agents. No live execution in
this change.

B01–B08 exercise actual MissionStore creation and policy, explicit owner
authority, exact origin after lost local acknowledgement, unreplayed
reservation without native record, objective close, expiry, owner/scope
fencing and unverified remote dependencies (the latter uses a controlled
ledger fixture). No completed worker execution is asserted by these tests.
Run `python -m unittest discover -s tests -p "test_collaboration_dynamic_native.py" -v`.

## NA-08.14.3b — evidence-bound native result reports

No additional configuration or model turn: an enabled dynamic native bridge
can queue one Host-generated report per observed terminal native commitment.
The same local objective/owner/generation/deadline, accepted receipt,
exact origin and result digest, usable existing discussion and formal event
budget apply. The report follows the accepted event in its original Issue
or PR, never opens a new Issue, and uses the existing durable reservation
and receipt path. Source observation and publication are separate.
The initial pilot uses a short deterministic readable statement, not a
model-authored interpretation of evidence. Completed reports include the
exact head SHA, commit link and completion record digest; other statuses
map to incomplete, blocked or unknown without claiming success. The
completion record itself is not exported. Peer cognition can observe the
report and choose a further useful proposal or wait. A digest is not
independent verification or proof of semantic correctness. No automatic
acknowledgement, remote dependency admission, integration or objective
completion is introduced. A report consumes a formal event slot, not a
model turn; if budget, deadline, route, another pending effect or authority
blocks it, the local native result remains available via status. Claimed
publication is never retried. Discarded reports are not regenerated.
Disabling native bridge prevents new report publication; existing
authenticated receipts may still reconcile under a live negotiation grant.
No live GitHub/CWA or end-to-end native worker run is established here.

R01–R08 cover real native expiry, exact completion identity (controlled
terminal observation, not execution), inconsistent completion, lost POST
receipt/restart, changed result, disabled bridge and objective close,
incomplete history and expired commitment. No report creates a new Issue.
Run `python -m unittest discover -s tests -p "test_collaboration_dynamic_reporting.py" -v`.

## NA-08.14.3c1 — independent exact-source inspection

Opt in `COLLABORATION_DYNAMIC_SOURCE_REVIEW=on` with existing dynamic
negotiation. No native execution required on reviewer. A completed development
report by another performer for a locally proposed commitment, on its
verified existing route, can trigger one local review. Reserve one existing
negotiation turn before acquiring source; no retry of interrupted acquisition
or cognition. No new issue, comment or automatic acknowledgement. The
reviewer's authenticated read-only GitHub adapter fetches reported exact HEAD,
tree and regular UTF-8 blobs for the allowed task paths (24 KB total);
validates returned commit/tree identity and Git blob SHA-1 and size. Absent
paths are represented explicitly; nonregular, oversized, inaccessible or
empty sources fail closed. No branch/current HEAD, trusted base, whole-task
delta, test execution or remote completion record verified. This is an
exact-source inspection, not a full independent execution verification.

Cognition sees exact source and original criteria and must return one
assessment per criterion, bound to the source digest. Verdict is revise,
unknown or source_consistent, never an approval. Raw source stays in local
review storage and the explicitly enabled isolated model call; later
negotiation sees only bounded assessment, not source. Existing conversation
identity and generation fences apply. Stale local report/route or stop
discards pending decisions. Owner status shows local review state/verdict.
No dependency release, public review receipt, automatic correction or
objective completion; next provide a verifiable shared result/base/evidence
contract and exact dependency binding before enabling those effects.

S01–S08 test actual negotiation/review storage, controlled native report and
Git object observations, valid source, corrupt blob, nonregular file,
inconsistent assessment, restart, stop, incomplete report and incomplete
discussion history. They do not execute reviewed code or verify a live model.
Run `python -m unittest discover -s tests -p "test_collaboration_dynamic_review.py" -v`.

## NA-08.14.3c2a — shared evidence descriptor and independent delta

A new optional completed development report field, evidence, carries a
bounded versioned descriptor: direct parent SHA/tree, result tree,
exact sorted changed paths and normalized delta digest, source Host
scope-observation digest, optional test-observation digest. It is derived
only from the current validated native scope bundle and single-task
lineage, not from model text. No raw completion record, private owner/chat
identity, source, test names or logs are exported. Older reports without
the field remain readable; old agents do not accept the extended schema,
so upgrade both peers before using it. A missing or inconsistent local
bundle yields the existing limited report, not fabricated evidence.

An independent reviewer fetches the declared parent commit and complete
tree as well as the reported result, checks direct lineage/tree identity,
recomputes the full regular-file leaf delta against the immutable offer
paths and compares the descriptor. Outside-scope modifications or
mismatches are structural observations; a favorable model verdict cannot
override them. Scope verification is relative to the reported direct
parent, not proof that this parent was originally authorized. A peer's
test or scope observation digest remains an attributed claim until the
underlying evidence is verified. No peer code execution, automatic
acknowledgement, remote dependency release or merge. Dependency execution
requires an exact admitted base containing predecessor results, not merely
a positive inspection. The existing local-only dependency guard remains
unchanged in this slice.

E01–E05 exercise controlled native bundle projection, backwards-readable
report validation, independent delta/lineage/scope/digest checks, structural
review verdict guard, and extended report transport into actual review
storage with controlled GitHub/model I/O. Run
`python -m unittest discover -s tests -p "test_collaboration_dynamic_evidence.py" -v`.

## NA-08.14.3c2b — opt-in one-hop verified dependency and base admission

Both owners can register an extended objective manifest with the same optional
`chain` object: `{"base":{"ref":"refs/heads/main","sha":"<40 hex>"},
"base_tree":"<40 hex>","ci":{"workflow_id":123,"path":".github/workflows/tests.yml",
"job":"unit"}}`. Values must be actual known repository values. This explicitly
authorizes the root SHA/tree and selected existing workflow/job as a dependency
admission policy. No workflow creation or triggering. The selected workflow
path must not be in the objective write allowlist. Old manifests still permit
independent work; dependent native launches without an explicit chain are
blocked (including previous local-only dependency candidates that would have
started on a default base). Upgrade both agents for extended manifests.

For root work the exact root ref/SHA/tree is bound in the native origin;
MissionStore checks the actual pinned SHA/tree before invocation. One dependent
commitment may inherit one acknowledged development predecessor that was a
direct child of this root. Multiple predecessors, deeper chains, analysis
dependencies, and missing evidence remain blocked. No implicit merge or branch
mutation. Existing worker receives the pinned SHA, not current default HEAD.

A remote result requires the local proposer's independent matching source
assessment, matching full delta against the approved root, exact report and
same-route receipt, and observed successful explicitly selected GitHub Actions
push workflow/job on the reported SHA in the same numeric repository.
Only complete bounded run/job listings are considered, no inferred status.
The adapter enqueues one deterministic acknowledgement after these checks;
it uses the existing outbox and consumes an event slot, not a model turn.
The receiving local dependent performer must have its own exact stored
review/CI proof and sent acknowledgement receipt. A local predecessor uses
its own exact native completion and an authenticated acknowledgement. No
peer's acknowledgement alone admits remote work. No independent test
execution is performed here; provider job success is a limited observation,
not proof of complete test coverage or correctness. The CI observation is
historical at admission, not continuous monitoring of reruns. No native
execution of peer code for review. Existing source-review opt-in is required
for new acknowledgements. A missing/pending CI result blocks remote launch.
Owner, generation, deadline, exact origin, path scope and single-lane quotas
still apply. Local result and acknowledgement references are immutable;
known stale routes block new reservations. A claimed external effect cannot
be rolled back by a later observation.

A confirmed local verification acknowledgement also gives one bounded
follow-up cognitive wake; ordinary own messages do not. H01–H05 cover
actual native root pin, controlled peer completion + independent source
inspection + exact CI observation + receipt-gated acknowledgement +
dependent native grant, altered proof, failed/foreign CI and legacy or
multi-parent dependency denial. Controlled terminal/CI observations
are not actual test execution or live GitHub verification.
Run `python -m unittest discover -s tests -p "test_collaboration_dynamic_chain.py" -v`.

## NA-08.14.4a — bounded objective-level assessment

Opt in with `COLLABORATION_DYNAMIC_OBJECTIVE_ASSESSMENT=on` and dynamic
negotiation. After a nonempty graph has no offered/accepted/release-requested
commitments or outstanding local work/publication/review, evaluate the
original objective and every original criterion. Require fresh usable
discussion observations for all current terminal event receipts. The
checkpoint includes attributed peer reports, local terminal native
observations, local advisory reviews and any exact validated local
dependency proof. It explicitly marks integrated result unverified.
No raw native owner/chat IDs, source or private logs are included. An
authenticated report is not proof of its claims. Model references must
name actual checkpoint facts. Positive criteria require some local
supporting observation; that requirement is not semantic entailment.

One debit from existing negotiation budget per distinct material
checkpoint, maximum three per objective. No timer retry or interrupted
assessment replay. Stale state, stop, generation, conversation identity,
and route freshness are checked before recording. Recommendations:
continue, wait, stop_unresolved, stop_candidate. The latter requires
all original criteria supported, exactly one reported HEAD and a local
native or dependency observation. Multiple reported HEADs are treated
conservatively even when a linear history may include predecessors.
There is no proof of full integrated behavior, and no completion or
execution authority. A current continue recommendation may wake one
ordinary bounded negotiation turn. Other recommendations are advice
to avoid unnecessary work, not revocation or global termination.
Assessment is local and visible via dynamic-status; no new publication,
Issue, native launch, merge or automatic close. A separate shared
objective completion contract must verify the selected whole-project
result and obtain independent agreement.

## NA-08.14.4b — two-party objective completion pilot

Explicit opt-in on both Hosts: `COLLABORATION_DYNAMIC_OBJECTIVE_COMPLETION=on`
requires objective assessment. The first contract supports two participants,
a common chain manifest with fixed root and selected CI, exactly one
acknowledged directly rooted development result with distinct performer
and proposer, and no other outstanding obligations (other commitments
must be declined or released). Multiple reported HEADs, multi-parent
composition and deeper chains do not qualify.

Each Host independently requires a current local stop_candidate assessment,
with every original criterion referencing a local native or dependency
observation of the same result. It independently re-reads the exact Git
commit/parent/tree delta and selected CI job. A provider success is a
historical observation, not independently executed tests or proof of
semantic correctness. The vote binds the objective digest, entire sorted
authenticated commitment event/receipt history, result and report digest,
acknowledgement, delta, route and exact CI run/attempt/job. The local
assessment digest is attributed, not shared as private model reasoning.

At most one durable completion vote per participant/objective (separate
two-vote ceiling, not a model turn or commitment event). Publish via the
existing reservation and receipt barrier on the result's discussion.
After queuing its own vote the Host fences new dynamic negotiations and
native grants for this objective, including after restart. Incoming
observations are still allowed. Changed history, failed publication,
conflicting votes or expiry may leave the objective frozen/unresolved;
no automatic revote or replay. Owner can close the local grant. A new
objective requires a new explicit grant, not reset of the old vote.

Only after a fresh bounded scan verifies all relevant receipt histories,
both authenticated distinct matching votes, exact same CI observation,
current local basis and own sent receipt, atomically record agreement
and close the LOCAL dynamic objective. Both replicas derive the same
completion digest. No remote close, automatic merge, global project
termination, semantic certification or guarantee of simultaneous
completion; a peer may stop before seeing the final receipt. Completed
records are historical, not continuous monitoring of later edits or CI
reruns. Other independent natural/project grants are unaffected. Older
agents do not recognize this vote protocol; upgrade both peers.

Z01–Z05 exercise two independent stores, controlled native completion,
Git/CI/model observations, matching votes and local closure, lost response
and restart, different CI identities, edited vote, failed CI and stop.
No actual worker or CI job is executed by these fixtures.
Run `python -m unittest discover -s tests -p "test_collaboration_dynamic_completion.py" -v`.

## NA-08.15.1 — durable multi-objective attention

`COLLABORATION_DYNAMIC_MULTIPLE_OBJECTIVES=on` allows local explicit
registration of up to four concurrently live dynamic objectives. Same
numeric repository requires disjoint existing discussion numbers and
case-insensitively disjoint exact path scopes (including path prefixes).
A chain CI workflow path cannot overlap another objective's write scope.
Repository identity and both registration rows are now checked/inserted
in one SQLite writer transaction. No new issue is created. The flag
controls new concurrent registration; already registered objectives
remain bounded by their original owner/generation/deadline and can be
closed individually. Disable negotiation or stop to revoke effects
through the existing authority path.

At most one dynamic objective per 30-second poll gets a serial
collaboration attention slot. Least recently selected comes first;
selection order and count are durable, including idle/frozen/failed
visits. No model call or event budget debit merely for selecting a slot.
Only that objective's routes are scanned; old context is invalidated
before fresh reads. Publication, reviews, objective evaluation and
native claim still require their existing local evidence and fresh
route guards. The single completion freeze now applies to the selected
objective, not all goals. Repository/route read failures do not prevent
the next objective receiving its slot. No concurrent CWA calls in this
lane; one local native mission/uncertain launch remains a global barrier
to a second launch, not to negotiation elsewhere. Status displays slot
and visit counts. This is fair round-robin attention, not inferred
semantic priority, cross-replica resource locking, automatic recovery
of abandoned launches, or multiple parallel workers. Poll duration
and external I/O can delay slots; no real-time latency guarantee.
Existing v1 and natural/project lanes remain separate; cross-lane
fairness is a later slice.

A01–A07 cover explicit opt-in, atomic registration, overlap/limit denial,
independent context/receipt transport, restart fairness, lost receipt,
isolated completion freeze, unreachable route, expiry, stop and the
single native launch barrier. Controlled GitHub/model I/O, no live
worker or remote repository effects.
Run `python -m unittest discover -s tests -p "test_collaboration_attention.py" -v`.

## NA-08.15.2 — readiness and priority arbitration

Opt in with `COLLABORATION_DYNAMIC_PRIORITY_ATTENTION=on` on the dynamic
GitHub adapter. Default remains durable round robin. No new model call
for choosing a goal. Local scheduling hints, in descending base score:
native terminal result awaiting report (95), queued publication (90),
uncertain publication reconciliation (80), assessed root report awaiting
selected CI (75), locally eligible native candidate with a free dynamic
launch slot (70), unconsumed relevant peer event (65), new cached peer-comment revision (60), initial context (40),
idle/awaiting completion/budget exhausted (0). Add 15 for a live objective
or relevant live commitment deadline within 180 seconds, only for positive
hints. New goals get a first observation; after six skipped selection
slots an overdue goal takes precedence over readiness (oldest first).
With several simultaneous overdue goals the oldest is served first;
this is a slot-age threshold, not a real-time deadline guarantee.
Tie-break by oldest last slot then immutable objective ID. Selected
reason/score and per-goal peer revision watermark are stored atomically
with the attention slot. Cached revision hints count only comments by
configured other participants on the registered routes, not own posts.
They can be partial/stale and are consumed for scheduling at selection,
not as formal event admission. Regular fresh scans still reconcile
actual events. No time-based new cognitive trigger, no authority,
no new Issue, no retry of claimed effects. Native hints require the enabled bridge; CI hints require enabled
source review. A native candidate still needs fresh route context,
an available MissionStore/executor and exact admission. A high score
is a candidate for attention, not a guarantee of executable work; existing exact
publication, review, native and budget gates remain unchanged.
Waiting goals still receive observations. No semantic priority model,
cost prediction, automatic worker preemption, or cross-lane fairness yet.

P01–P07 cover actual priority transport, persisted age override under
continuous ready hints, peer versus own comment hints without model wake,
deadline scoring, round-robin compatibility, lost publication without
replay, real native expiry as a report-priority hint and native candidate scheduling without launch. No live GitHub
or model calls in these fixtures.
Run `python -m unittest discover -s tests -p "test_collaboration_priority.py" -v`.

## NA-08.15.3 — cross-lane resource arbitration

Opt in with `COLLABORATION_CROSS_LANE_ATTENTION=on`. The isolated
collaboration client is serially shared by four configured lanes:
legacy/shared dialogue and integration, dynamic agency, project
initiative and natural dialogue. One configured lane per existing
collaboration exchange gets a durable least-recently-selected slot;
ties follow the fixed lane order. Selection occurs before external
I/O and survives a restart, including idle or failed slots. Disabled
lanes are excluded. No fallback to another lane within a selected slot:
continuous dynamic progress cannot consume all project/natural slots.
The existing dynamic priority scheduler still selects within its lane.

Legacy transport sync and admission of received records remain on
each exchange. With arbitration enabled, a failed legacy sync does not
prevent a selected independent natural/project/dynamic turn; shared
effects still require successful sync. All existing fresh-read,
publication, generation and budget gates remain in force. No additional
model call for arbitration. Emergency stop still fences admissions.
An initiative now checks for an active native mission before consuming
its single launch claim; it can wait without becoming falsely blocked.
Shared and dynamic native bridges still use the same MissionStore,
and the existing worker lock and native mission tick order remain
unchanged. Native mission progression, Telegram control and independent
read-only observation are not scheduled by this arbiter.

This is fairness of collaboration lane visits, not a global CWA
quota, time guarantee, shared-lane internal fairness, semantic priority,
native worker preemption, or distributed lock. An occupied serial
client or slow sync can delay all visits. Dynamic scans retain their
existing 30-second throttle; a visit may do no work. Default off
preserves the old collaboration routing order.

L01–L07 cover persisted rotation, disabled lanes, Host routing,
legacy compatibility, transport failure isolation, stop, and preservation
of a ready initiative when the native slot is busy. Controlled I/O only.
Run `python -m unittest discover -s tests -p "test_collaboration_lane_attention.py" -v`.
