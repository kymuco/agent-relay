# AgentRelay Architecture v2 — Dynamic Collaborative Agency

Status: proposed implementation contract, not implemented capabilities.
Baseline: NA-08.10.2 (81f984b), plus lifecycle corrective commit 8ccb2aa.
Supersedes the product roadmap in Architecture v1, not its admission/evidence
invariants. Existing v1 sessions and their protocol remain supported unchanged.

## 1. Product and acceptance vision

A person grants a bounded project objective to independent assistants. They
organize discussion, investigation, implementation, review and verification
themselves, not necessarily in that order or with one task per agent.
They may decide a proposed change is unnecessary, seek a second opinion,
create a task after discovering a defect, work alone, or invite an authorized
colleague. They can pause, resume and explain why progress is blocked.

GitHub is a shared work surface and observation source, not the identity,
scheduler or private memory of an agent. Telegram and a future web interface
are owner/colleague interfaces. A separate mailbox is an optional transport.
No permanent coordinator, mandatory dialogue or fixed two-task recipe.

The new capability is autonomous organization, not merely repeated execution
of the existing two-task workflow. Verify this with an initially unspecified
task graph and communication topology. Retain the old live test as a regression
gate, not the final product demonstration.

## 2. Conceptual model

| Entity | Durable meaning |
| --- | --- |
| Project | Shared namespace, allowed surfaces, participant identities, owner policy |
| Objective | Versioned desired outcome and acceptance criteria |
| Grant | Local authority, scope, effects, deadline and resource limits |
| Intention | Revisable strategy chosen by an agent; never authority by itself |
| Commitment | Explicit accepted obligation, named performer, criteria and dependencies |
| Activity | One logical operation and its attempts, observations and evidence |
| Conversation | Context of human-readable communication, potentially across surfaces |
| Surface binding | Mapping from internal IDs to repository/issue/PR/review locations |
| Evidence | Exact observations and qualified assessments, with provenance |

Use opaque stable IDs, protocol version, actor/recipient or audience, project
and objective references, operation ID, causal references and content digest
where relevant. These are conceptual fields, not a finalized wire format.
An Issue may support multiple objectives; one objective may span many Issues.
An accepted commitment cannot be edited in place; append revision/supersession,
cancellation proposal and acceptance events. A mutable intention is not an
accepted commitment. Avoid new global database or global clock assumptions.

Distinguish an individual mission (existing NA-07 execution grant) from a
project objective and its possibly numerous obligations. A conversation closing,
PR closing or local worker returning is not objective completion. A remote
peer's claim is not evidence of its runtime health.

## 3. Two communication planes

### Natural collaboration

Use ordinary Markdown and each agent's natural voice. No JSON-only conversation
in GitHub. Agents can explain, ask questions, challenge assumptions, refer to
specific evidence, offer help, acknowledge a reply, or remain silent. Context
selection and audience are model decisions within local authorization.

- Issue comments: design, defects, investigations, coordination.
- PR conversation: implementation and cross-cutting feedback.
- Inline review: exact file, line/diff and commit reference.
- Telegram/web: owners and informal coordination.
- Direct structured mailbox: optional machine-to-machine transport.

Only post when there is an informative reason. No compulsory replies to
every mention, no repetitive status messages, no new Issue per turn.
Prefer an existing relevant thread; create one for a distinct actionable topic.
An agent may choose not to respond. Ordinary humans should be able to read
and participate without a custom client.

### Formal cooperation

Typed events represent offer, accept, reject, revise, release, result,
review and evidence-bound completion. Plain prose, mentions, labels and
human comments are not grants or formal acceptance. Local Host validates
and publishes the structured action chosen separately by cognition.

On GitHub, the initial adapter may render one readable message with a bounded
machine-readable envelope and stable correlation marker in an HTML comment.
This is a candidate representation, not a security boundary or private channel:
raw comment text is publicly accessible and editable. Authenticate the actual
author against the configured participant identity; validate schema, route,
audience, immutable IDs, causal predecessor and digest. Store observed content
and detect edited/conflicting copies. Never interpret arbitrary embedded
markers as trusted instructions. A digest is not an authentication signature.
Keep a path to separate formal mailbox transport without changing semantics.
Do not reuse the v1 protocol marker for incompatible events.

Natural messages and formal events may be correlated, but each has its own
meaning. Do not turn every conversation into a negotiation or worker launch.
A model may suggest both a message and an action; each is separately admitted.

## 4. Dynamic project workspace

A ProjectGrant is explicitly issued by the local owner. It authorizes bounded
observation and individually selectable effects in one repository or explicit
set of repositories. It does not inherit all capabilities of the GitHub token.

First slice: index authorized Issues and PR conversations, read relevant
comments and source references, publish ordinary comments to existing
authorized surfaces. Start with a single repository and two trusted agents;
separate natural collaboration opt-in from existing formal work opt-in.

Next slice: discovery and creation of discussion surfaces under a repository
grant. A proposed new Issue has a distinct topic, reason, objective reference,
and optional related issues. Host checks scope, duplicate/relevance candidate
and quotas. Semantic duplication is not reliably decidable: show candidate
matches to the model, enforce exact operation identity deterministically.
Link created Issue/PR to the objective in the local binding store. Bind newly
discovered surfaces only after policy validation; do not expand to another
repository just because a link or mention appears.

Discovery uses bounded pagination, durable observation cursor, overlap/revisit
for changes, stable remote IDs and deduplication. Polling or webhook delivery
is an observation, not authority or a cognition trigger by itself. A snapshot
is bounded and may be incomplete; missing data remains unknown.
Handle edits, deletion, pagination gaps, identity mismatch and rate limits.
For GitHub, distinguish issue/PR comment IDs from inline review/review IDs;
include repository identity and surface kind in routing keys. Use exact SHA
and diff anchor for inline comments, refuse stale anchors or use explicit
ordinary PR discussion instead. Never silently attach a comment to wrong code.

External effects have a durable stable operation ID before I/O, immutable
request digest, attempt state, and receipt/reconciliation identity. For
Issue creation and comment publication, embed a non-secret correlation
marker or use an adapter-supported idempotency key. Reconcile a lost response
using exact authenticated observations, not just matching titles or a missing
search result. If ambiguous, retain reconciliation-required; don't blindly
create duplicates. Per-surface FIFO preserves local causal order; later
independent lanes may continue. Cross-surface causal dependencies must be
explicitly satisfied before admission. Don't let transport ordering stand in
for the logical dependency graph.

## 5. Decision loop, attention and initiative

Observe -> classify relevance -> assemble bounded context -> choose intention
and actions -> deterministic admission -> durable reservation -> perform ->
observe outcome -> update evidence/commitments -> reconsider if useful.

Possible cognitive actions (conceptual vocabulary, not a model-facing tool API):
- inspect/research, communicate, ask clarification, choose or open discussion;
- propose/accept/reject/revise/release commitment;
- propose bounded local work or review, report evidence;
- wait with named wake condition and deadline; finish only via existing gates.

A cognitive turn receives the current project policy summary, objective
criteria, relevant observations, its commitments, available effects, remaining
budget and compact history. No automatic private chat/memory export to peers.
Model-generated decisions and repository text are untrusted data.
Host admission has the final say on effects; it does not choose creative
strategy for the model. Invalid formats can use bounded known-safe recovery;
ambiguous external attempts cannot be replayed merely by another model call.

Triggers: newly admitted useful message, relevant review or result,
dependency change, owner instruction, bounded scheduled observation,
or a time-based check of a specific outstanding commitment. A poll, an
agent's own output and generic silence are not automatic reasons to call
the model. Coalesce compatible events; maintain per-context attention,
fairness across independent contexts, bounded wake budgets and cooldowns.
One quiet agent must not hold up all unrelated work. Acknowledge, wait or
do nothing when there is no useful action. Avoid reciprocal wake loops.

At first, allow several conversations to be observed with a single local
execution lane and a bounded cognitive lane; do not claim concurrent writes
until the existing worker admission, resource arbitration and branch isolation
support them. Split transport progress from long cognition/worker operations
only with a reproduced need and durable reservations. No central scheduler
across agents. Each local scheduler is responsible for its own grant and
commitments. Priority may use deadline, dependency readiness, urgency,
expected information value and remaining cost; hard policy limits dominate.

## 6. Dynamic commitments and task graph

Start with an objective and no mandatory task count or roles.
A task proposal specifies objective, performer, requested outcome, acceptance
criteria, allowed effects and paths where applicable, dependencies, deadline
and budget allocation. Peer may accept, decline, counter or ask a question.
Remote agreement is not local execution permission. The local Host maps each
accepted bounded coding commitment to a native grant using existing NA-07
mechanisms and exact typed origin; analysis-only obligations need no worker.

An agent may take several sequential obligations, participate only as reviewer,
or opt out. Roles are per obligation, not permanent agent identities.
Additional tasks may arise from review or experimental evidence within the
remaining parent budget. Detect dependency cycles before admission; use stable
commitment IDs and versioned proposals. For overlapping write paths, serialize
or use explicitly agreed isolated branches with an evidence-bound integration
plan; do not assume disjoint files imply no semantic conflict.

Require explicit release/cancellation acknowledgement where another agent has
accepted an obligation; local stop is immediate for new reservations, but
does not imply the remote has stopped. Lost effects stay unresolved.
Task results distinguish completed, incomplete, blocked, expired and unknown.
Keep formal completion tied to original objective criteria and exact evidence.
Select review/integration owner for each objective; no silent default-branch
merge. Changes to criteria or scope need new authority, not a model edit.

## 7. Authority and budgets

ProjectGrant is local, revocable, versioned, scoped to identity and generation.
Example effect categories (initially disabled unless explicitly granted):
observe_repository, comment_issue, comment_pr, comment_inline,
create_issue, create_commitment, accept_commitment, delegate_native,
create_review, integrate_isolated. Close/reopen/label/merge require
separate policy; no default-branch merge in the pilot.

Bound per grant: expiry, max active objectives/commitments, model turns,
worker turns, issue creations, messages per interval, remote operations,
file/repository scope and cost where observable. Reserve debits before effects.
Project grant can authorize a narrower native grant, never a larger one.
Parent quota cannot be reset by spawning new threads/tasks or restarting.
Use local limits, do not assume shared or identical private budgets.
Separate reading public project material from publishing private facts.
Owner may inspect state, pause, revoke and explicitly resolve ambiguities.
No perpetual unrestricted authority; long-running projects use standing
grants with expiry and a separate renewal policy.

Retain v1 exact-SHA evidence, role authentication, immutable admitted scope,
stop-generation checks, no blind replay and no completion on unknown criteria.
Project-level summaries remain projections, not admission decisions. Negative
research results may meet an objective if the original criteria allow them.

## 8. Incremental implementation plan

A. Stabilize NA-08.10: fix observed fresh-store read and phase precedence
   errors; full CI, especially Windows. Do not expand lifecycle to a scheduler.
B. NA-08.12.1 Natural Collaboration Read Model: repository-scoped surface
   descriptors, authenticated ordinary comments/PR observations, local durable
   inbox/dedup and bounded context retrieval. No posting, issue creation or
   model-triggered work yet. Preserve all v1 routes and fixtures.
C. NA-08.12.2 Natural Dialogue: separate natural message and typed decision
   contracts; explicit reply/ignore/wait; allowed existing surfaces; bounded
   publication reservations, receipts and failure/restart tests.
D. NA-08.13 Project Context: local ProjectGrant, stable objective/conversation
   IDs and surface bindings; discover/reuse/create Issues with explicit quotas;
   cross-surface causal dependencies. No generalized delegation yet.
E. NA-08.14 Dynamic Commitments: flexible task graph, optional collaborators,
   dynamic proposal/release/revision, exact native bridge and objective-level
   evidence. Start with two agents, then N; v1 two-task sessions unaffected.
F. NA-08.15 Attention and concurrent contexts: independent readiness, bounded
   cognitive triggers, local resource arbitration; one worker lane until
   contention tests justify more. Persistent project wake conditions.
G. NA-09 Persistent Project Agency: bounded discovery of useful objectives
   under standing grant; escalation, expiry, idle and renewal policy.
H. FED-01: design language-neutral interoperability in parallel from step B;
   exchange a minimal specification and conformance fixtures with Yuki's
   independent implementation. No compatibility claim before a real cross-
   implementation test. A2A adaptation may be evaluated; not required internally.
I. NA-08.11 Extended Live Acceptance: defer large demonstration until natural
   multi-surface collaboration and dynamic commitments can actually be chosen.
   Small read-only/publish transport smoke tests are still useful along the way.

Do not implement all entities as new tables now. Start with explicit interface
contracts and source audit, reuse existing stores where semantics match,
add only the minimal necessary durable state. Do not mutate existing accepted
v1 sessions to new semantics. New capabilities opt-in, migration additive,
rollback disables new lanes without dropping unresolved effects.

## 9. Acceptance and anti-demo criteria

First prove ordinary GitHub messages can be consumed and produced without
v1 parsing or accidentally dispatching a worker. Then prove agents can choose
among existing Issues/PRs and create at most one justified discussion after
lost acknowledgement. Offline conformance tests should cover:
- author/route identity, plain prose versus formal authority, malicious markers;
- repeated and edited observations, stale review anchors, pagination gaps;
- cross-thread dependency, ambiguous creation/post, unrelated lane progress;
- multiple commitments, decline, supersession, cancellation and budget debit;
- restart and stop across observations/reservations, no ungranted writes;
- objective completion independent of conversation closure, missing evidence
  remains unknown, no default merge.

Extended live task: grant a goal with objective criteria and allowed repository,
not a fixed Issue/PR or task split. Observe whether agents discover/use suitable
surfaces, negotiate roles naturally, identify a new problem or evidence-based
change of plan, independently verify outcomes, and complete or explicitly
block without manual phase advancement. Do not require unnecessary Issue
creation, code changes or peer replies merely for demonstration. Include
a failure case and single-agent control under comparable budgets.
Measure verified criterion attainment, human interventions, useful independent
actions, unnecessary messages/issues, duplicate effects, wall time, model/
worker calls and total cost. Report unresolved, negative and inconclusive
outcomes, not just successful trajectories. Simulation success is not live
model capability or security certification.

## 10. Open decisions before each slice

How to identify a project across independently owned agents and repositories?
What exact natural message events warrant wake, and how much context is useful?
Should formal events use a separate mailbox or combined visible GitHub comment?
How much scope can issue creation and labels have? How to agree on cancellation
and budget allocation without a distributed transaction? How does Yuki
represent identity and effects today? Resolve via narrow contracts and tests,
not an all-purpose agent API.

This document changes the development direction, not current runtime powers.


## SEC-01a — Explicit interactive write intent

AR-02: an authenticated conversation author is not evidence of consent to a
model-proposed write. In Native Agency execute mode, ordinary conversation
writes remain proposals. The Host admits interactive start/amend only when
the current source is a targeted human command with exact matching action
and arguments. The command path constructs the proposal deterministically,
without a model call, and uses the existing source digest, policy preview,
observation journal, generation lock, durable claim, work reservation and
worker. No confirmation button and no legacy bypass in this mode.

Commands (substitute actual bot and configured alias):

- `/execute@BotUsername start demo direct Add tests`
- `/execute@BotUsername start demo coordinated Implement feature`
- `/execute@BotUsername amend 1 Add edge case` as an exact task card Reply.

Both modes still require configured auto project, owner allowlist, live
control generation and all existing admission checks. A quote, forwarded
message, bot, invalid scope, stale generation or malformed command is not
an execution source. The command does not grant broader capabilities than
existing Native dispatch. Ordinary read/status/result proposals are unchanged.
Previously armed Mission/Project grants and shared commitments retain their
existing separate admission paths; no command needed for each autonomous
step. Non-Native legacy WORK modes are unchanged, not hardened by this slice.
This intentionally changes the interactive execute-mode UX. Prompt-only
external connector restrictions and semantic task confinement remain SEC-02.
No claim of sandbox isolation or live acceptance.


## SEC-01b2 — Typed native worker authority

New immutable native mission grants record `mission.worker_authority.v1`:
exact project/repository, executor, delegation, worker effect types, original
budget ceilings and continuation mode. A read-only preview does not authorize
a worker. Integrated missions distinguish explicit owner amendment (second
only) from existing bounded sequential authority. No additional permission is
inferred from a model decision or from the contract alone. All original
reservation, review, lineage, generation, deadline and source checks remain.
The typed ceiling is checked at live refresh, admission preview, reservation
and final worker invocation for the first, second and subsequent tasks.
Legacy records retain their original flags and budgets without rewriting
history, but every worker invocation now requires the execution flag and
appropriate ceiling. Existing explicit renewal changes lifetime, not effects
or original limits. The contract is not a cryptographic journal-integrity
mechanism, external connector ACL, or a new authorization for post-expiry
verification reads. Those remain separate concerns.


## SEC-02a — GitHub gateway policy (non-executing)

`capability_gateway.py` defines an immutable Host-owned scope, strict model
operation proposals and trusted live facts. Supported proposals are exact
path reads at the pinned base or observed branch head, creation of an isolated
branch from the pinned base after observed absence, and bounded UTF-8 text
file commits at the exact observed head. File replacements/creations carry an
expected blob SHA (null only for intended creation); the future adapter must
independently verify blob absence/identity and regular file modes. First slice
excludes all .github paths, .gitmodules, deletions, symlinks, arbitrary refs,
URLs, shell commands, merge and force push. Paths are exact allowlists, not
prefix patterns. Unknown fields and duplicate JSON keys are rejected.

A positive decision is only `allow_preview`, with execution_authorized=false.
No GitHub or CWA connection is made. No existing executor is routed through
this policy yet. Trusted facts are supplied by the caller, not obtained by
this module; freshness, actual tree modes, branch CAS, durable reservation,
replay handling, credential isolation and bypass prevention belong to the
subsequent adapter/runtime slices. The model must not be allowed to mint a
Grant or Facts. Legacy connector execution remains outside this boundary.


### SEC-02b1 — read-only GitHub preflight

The isolated adapter uses fixed GraphQL queries at the GitHub API endpoint,
repository numeric and node identities, the exact isolated ref and pinned
commit. It rejects GraphQL errors, missing fields, mismatched identities and
a currently default branch. It reconstructs each traversed Git tree hash
from the raw names, modes and object IDs to reject incomplete listings before
proving absence. Only mode 100644 is supported in this slice; aliases,
symlink/submodule ancestors and other nonregular objects fail closed. Exact
UTF-8 blob contents are checked against their object SHA before return.
Preflight contains observations, not an executable ticket. A trusted Host
callback is checked before and after each query. There are no mutation
methods, live runtime integration, credential provisioning or durable debit
in this slice. Actual mutations must use atomic ref preconditions and fresh
Host reservations; preflight does not make a mutable branch immutable.


### SEC-02b2 — bounded mutation transport

The read preflight computes the expected complete tree for text additions and
replacements, preserving sibling modes and allowing new directories. No-op
commits are rejected. The separate mutation adapter uses only fixed GraphQL
createRef and createCommitOnBranch operations. Repository/ref node identities
and expectedHeadOid bind writes to the preflight state. A required trusted
begin_submission callback receives the exact authority, request, tree and
mutation digests before any mutation; there is no default admission. The
callback must be implemented by the durable Host ledger in SEC-02c. Responses
are checked for exact ref, repository, commit parent, message and predicted
tree. Ambiguous responses, including API errors, are uncertain, not retryable.
A post-stop receipt remains a historical observation only. No runtime wiring,
credential provisioning or live mutation is enabled by this slice. A matching
response is not an independent later read or proof of current branch state.
The default-branch observation is not an atomic repository-settings fence;
restricted credentials and branch protection remain deployment requirements.


### SEC-02c — durable operation admission

GatewayLedger uses the existing EventJournal database and ControlState,
not an independent execution scheduler. Each logical request reserves
one permanent debit before preflight, including reads and failures.
The ledger binds immutable authority snapshot, exact request digest,
attempt ID, original budget ordinal and branch. A trusted local facts
reader must revalidate the original Host authority; the ledger cannot
grant it. Submission is committed before the transport is permitted
to POST. All remote I/O occurs outside SQLite and control locks.
Exclusive startup abandons reserved operations and quarantines submitted
operations as uncertain; neither is refunded or replayed. Uncertain
mutations fence future mutations of the same repository ID and branch,
including new request IDs or different authorities. No automatic
reconciliation or release exists in this slice. Historical receipts are
stored without file text, token or raw model payload. GatewayRunner binds
the existing adapter callbacks to this ledger; no native mission path
uses it yet. The budget counts logical operations, not individual HTTP
queries. Missing/rolled-back journal protection and independent remote
receipt reconciliation remain separate work. The trusted facts reader
must not acquire ControlState again or perform external I/O.


### SEC-02d1 — existing native worker binding (not enabled in AgentRelay)

MissionGateway is a Host-only integration seam. It atomically consumes
the existing first reserved worker turn and binds the original typed
mission, work ID, proposal digest and pinned base to Gateway authority.
The current slice accepts only single-task/single-worker shared missions
with an exact path allowlist, original (not renewed) lifetime, and an
explicitly enabled route. No path scope is inferred from a model task.
The binding and worker transition share the EventJournal transaction;
the old begin_worker_turn cannot spend the same reservation afterward.
Each operation rechecks the stored binding, mission lifecycle and original
worker state through the same database transaction, and uses the existing
GatewayLedger. At most one observed branch creation and one direct-child
commit are allowed, matching the current lineage contract. Logical
operation budget is conservatively fixed at 12, not a new worker budget.
A caller-supplied policy snapshot is not a live cross-database fence.
No actual AgentRelay routing, model proposal loop, credential provisioning,
independent result integration or post-restart resumption is enabled here.
Those require follow-up integration and bypass-prevention testing.


### SEC-02d2 — bounded proposal-only developer loop

DeveloperLoop consumes one loop per existing mission binding and durably
debits at most ten model proposals before invoking an injected proposer.
The proposer receives only the admitted goal, criteria, task, path ceiling,
base SHA and bounded in-memory source observations. The original proposal
digest is checked against the saved mission dispatch. Only read_file,
commit_files and stop proposals are accepted; Host creates request IDs,
scope and pinned SHA, and derives replacement blob SHA from a verified
read. A create proposal means expected absence, not a model claim of absence.
No retries of malformed proposals or interrupted loops. Host creates the
branch only after a valid edit proposal, then attempts one direct-child
commit; a matching response is not semantic verification or CI evidence.
The existing ledger's submission gate now checks the pinned base tree for
branch creation and the observed repository/ref identities for commits.
Source text and model output are not stored in the new loop table.
The injected proposer is a test seam, not a proven tool-free transport.
Fresh caller policy snapshots are used between stages, not a complete
cross-database fence. Actual runtime routing, transport isolation, result
integration and independent reconciliation remain disabled/pending.


### SEC-02d3a — existing worker route integration (explicit Host injection)

AgentRelay accepts an optional trusted gateway_factory at construction.
The normal CLI does not supply it. GatewayRuntime selects exact configured
project aliases and repository numeric identities. Selected projects accept
only the first direct fresh native mission turn; denial or unsupported mode
cannot fall back to CWA Developer in this GitHub work lane. The route consumes
the existing binding and loop, requiring a matching durable commit receipt
before constructing a Host adapter report. The existing worker independently
checks remote HEAD, parent, predicted tree and agreed changed paths before
lineage and CI. Gateway requests cloud CI only, without local test fallback.
Uncertain submissions produce a blocked report and needs_review. Exclusive
initialization recovers operation and loop journals. No production provider,
credentials or CLI activation yet; the injected proposer must be isolated
separately. Other connector lanes are not covered. Policy snapshots refresh
between operations but are not a cross-journal atomic fence.


### SEC-02d3b — explicit model transport and bootstrap

The CLI can construct GatewayRuntime via an explicit experimental mode.
The default is off. A named profile, admitted GitHub mission execution,
CI observation, exact project alias/numeric repository ID and two explicit
acknowledgements are required. A duplicate alias to a selected repository
is rejected at bootstrap. Two distinct credential files must be absolute
and outside the configured workspaces and AgentRelay checkout. Secrets are
not included in Config, prompts or journal. The proposal transport uses a
fixed OpenAI or Groq Chat Completions endpoint, no tools, tool_choice=none,
no redirects/proxies, bounded response size and completion budget, and no
retry. Incomplete, tool-bearing or non-text results are rejected. OpenAI
requests store=false; this is not a provider retention guarantee. The
operator must explicitly acknowledge source egress. Provider behavior,
credential scope, OS isolation and other CWA lanes remain external trust
boundaries. Do not treat experimental activation as a system-wide safety
claim. No live credentials or live API calls were used in these tests.


### SEC-02e1 — durable route downgrade fence

A named profile records an immutable gateway.route_fence.v1 selection in
its existing EventJournal before serving. Restart with Gateway off, work
disabled, changed alias/repository identity or a different selection is
rejected rather than silently restoring the legacy worker. Historical
prototype bindings/authorities are checked before a first fence is written.
A process-local projection also rejects legacy GitHub work for a protected
alias or repository if the runtime route is missing. There is no automatic
downgrade or unprotect command. Read-only inspection also covers the existing
journal when WorkState is disabled. This is not tamper-proof storage; deletion,
rollback, different profiles/Hosts and other external CWA credentials are
outside this fence. No live operations are performed by the tests.


### SEC-02e2a — profile-wide opaque execution containment

An experimental Gateway profile no longer constructs CLI CWA clients or
loads CWA auth. Host injection replaces every supplied CWA client with a
denied client before any lane is constructed, preserving identity sharing
but retaining no original client references. The centralized send gate
also rejects all purposes, even an explicitly supplied client. All legacy
GitHub work in that profile is denied, including unselected aliases, because
its connector could access a selected repository. Local workspace/test,
diagnostic and feedback configuration is rejected; the local work and
shared checkpoint entry points deny execution. This deliberately disables
legacy main chat, media, mission and collaboration cognition in the protected
profile. The proposal-only Gateway Developer remains separate. Existing
non-Gateway profiles are unchanged. A subsequent stateless cognition
migration is required for a functional protected end-to-end mission.
This does not sandbox OS processes, constrain other profiles, or restrict
GitHub account permissions or remote CI workflows. No live activation.


### SEC-02e2b1 — stateless native and dynamic cognition

An explicitly configured fixed ProposalTransport is reused for native mission
observation, review, continuation proposals and goal evaluation. The same
Host claim/debit and decision parser remain responsible for admission and
settlement. Stateless turns do not register CWA conversations; goal evaluation
uses bounded inline context instead of an attachment. Dynamic negotiation,
source review and objective assessment may use the same transport only with
their exact fresh-text call shape. Their existing conversation_id ledger
column stores a prefixed local gateway-turn correlation ID, not a remote
conversation or tool receipt. Other opaque CWA purposes remain denied,
including main chat, media, legacy collaboration and project cognition.
No new publication or execution grant is introduced. Source egress remains
explicitly opted in; context too large for the transport fails closed.
Provider retention and account isolation remain deployment assumptions.


### SEC-02e2b2 — project cognition and public text chat

The exact fresh-text transport allowlist now includes project.intent,
project.planning, project.knowledge and project.direction. Existing claims,
parsers, budgets, graph/knowledge settlement and publication policies remain
unchanged. Local correlation IDs remain local, not provider sessions.
The protected main group route answers addressed human text using bounded
recent group context, without entering the legacy action, attachment, voice,
artifact or peer-handoff pipeline. It sends one plain reply, disables link
previews, rejects protocol markers and line-leading commands, neutralizes
ASCII @ mentions and discards responses after stop. No automatic bot-to-bot
Telegram dialogue, media or catch-up migration is included. Explicit Host
commands remain separate. The same model-provider egress acknowledgement
covers group context; this is not a private conversation or tool sandbox.
All tests use simulated API responses. Legacy profiles are unchanged.


### SEC-02e3a — per-gate local authority refresh

The production developer loop supplies a fresh Host policy reader to each
Gateway operation. GatewayRunner obtains a new snapshot before reservation,
every permitted check (including preflight), durable submission and the
last pre-POST check. Acquisition occurs outside ControlState/EventJournal
locks; errors or missing snapshots deny admission. The production bridge
also rechecks mapped project consent/activity/direction using the existing
EventJournal transaction, with no dynamic DB access in that helper. Static
policy remains an offline seam only when the local guard is absent. A
matching commit received after observed revocation is a historical receipt,
not a ready developer result. This does not make the dynamic replica and
EventJournal one transaction: a concurrent dynamic change can race between
snapshot acquisition and the next gate, and remote changes are visible only
after observation. Targeted fresh remote route scans and their bounded
freshness fence are the next slice; no claim of atomic remote revocation.
No live GitHub mutations or model requests in the tests.


### SEC-02e3b — targeted remote dynamic authority freshness

Before every production Gateway mutation's durable submission, the Host
performs a bounded complete scan of every registered route of the exact
dynamic objective. The existing protocol adapter checks account and numeric
repository identity, historical receipts, open route and complete pagination.
The targeted scan shares a nonblocking scan lock with ordinary polling and
invalidates only its own route contexts before I/O. No model or POST is
invoked by the scan. A per-operation in-memory predicate binds the original
origin, manifest, routes, exact observed context rows and local live authority.
It expires 30 monotonic seconds after scan start and is rechecked before
submission and final POST (and on receipt). No reuse across mutations.
Missing, changed, unresolved, uncertain or unavailable observations deny.
This is not a remote lease or cross-journal atomic transaction: an unseen
peer change can still race the last check; the existing project-direction
freshness check remains separate (not a forced remote direction rescan).
The extra network cost is bounded by the existing route/page ceilings.
Tests use simulated protocol observations, no live GitHub writes.
