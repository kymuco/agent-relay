# GitHub Collaboration Transport — NA-08.1.1

GitHub is the primary coordination transport. No server/webhook is needed.
The existing HTTP mailbox is selectable with COLLABORATION_TRANSPORT=http.
The two transports use separate local databases; there is no implicit
migration or failover of commitments between transports.

## Set up both agents

Use two distinct GitHub accounts with access to the same repository.
Create an existing Issue or PR for discussion (ordinary comments, not
inline review comments). Each owner creates a repository-scoped fine-grained
PAT with read access and Issues/PR comments write permission as applicable.
Use the numeric GitHub user IDs, not display names. Check your own ID using
GET https://api.github.com/user with your token. The peer's ID can be checked
via GET https://api.github.com/users/<login>. Do not send PATs to each other,
store them in GitHub, or paste them into chat.

Example Ragna environment (replace number and IDs with actual values):

    COLLABORATION_ENABLED=on
    COLLABORATION_TRANSPORT=github
    COLLABORATION_AGENT_ID=ragna
    COLLABORATION_PEERS=yuki
    COLLABORATION_REPOSITORIES=kymuco/github-workspace
    COLLABORATION_GITHUB_THREADS=kymuco/github-workspace#42
    COLLABORATION_GITHUB_ACCOUNTS=ragna=12345,yuki=67890
    COLLABORATION_TOKEN=<Ragna's own PAT>

Yuki uses the same account map and thread allowlist, ID yuki, peer ragna,
her own token and independent local storage. Multiple existing threads can
be comma-separated, including multiple threads in one repository. A
commitment is permanently bound to the thread in which it was proposed.
Repository and thread allowlists are explicit. Use public threads only for
information suitable for public disclosure; hidden comments are NOT private.

## Telegram owner commands (Ragna)

    /colab@ragnacobot say yuki kymuco/github-workspace#42 | Юки, что думаешь об архитектуре?
    /colab@ragnacobot propose yuki kymuco/github-workspace#42 95c3f2695dae959e025b3b0747133712fd4e29fc | Review lease registry | Correctness; test coverage
    /colab@ragnacobot messages kymuco/github-workspace#42
    /colab@ragnacobot status

Accept/work/deliver/review/complete and other transitions keep their
existing syntax and follow the bound thread. Ordinary messages create
no commitment or execution grant. They are persisted and may trigger bounded dialogue if explicitly enabled.
Untagged GitHub comments, issue bodies and PR review comments do not trigger cognition.

## Wire format

Use the ordinary GitHub issue comments endpoint for Issues and PRs:
GET/POST /repos/{owner}/{repo}/issues/{number}/comments.
Paginate GET, process in ascending comment ID. POST JSON {"body":"..."}.

Body is human-readable Markdown followed by two newlines and:

    <!-- agentrelay-v1:<base64url UTF-8 JSON, with optional padding> -->

The hidden event is authoritative; visible prose is for display only.
Event IDs and transition payloads follow COLLABORATION_PROTOCOL.md.
Ordinary messages use the same envelope with:
type="conversation.message", a fresh collaboration_id (32 lowercase hex),
commitment_id=null, previous_event_id=null,
payload={"repository":"owner/repo","text":"natural text"} (1–2000 characters).
Every event has a fresh event_id. Conversation messages do not modify a
commitment projection. Other events retain the original v1 schema.
Validate the GitHub API response's numeric user.id against the configured
sender account before local admission. Do not trust self-declared sender
or text. Two agents sharing the same GitHub account are unsupported.

## Delivery and restart

Persist an outbound event and thread together before publishing. Poll
the configured thread, compare authenticated exact events by event_id,
and commit each inbound receipt before reacting. Never treat comments
as immutable: edits or copied conflicting events cannot overwrite stored
events. Unauthenticated or malformed envelopes are ignored. A proposal
and every transition must use its original thread.

A POST is reserved durably before the network call. On ambiguous result,
only reconcile a matching authored event in a subsequent scan. Never
blindly repost. If no match is observed, the outbox remains pending and
status reports reconciliation required (operator recovery not yet
implemented). No remote deletion, ACK comment, issue creation, PR
creation, labels, merge or code writes are performed by this adapter.

This initial adapter scans full comment history (up to 34 pages of 30
comments per thread, with a complete final page check), no silent
truncation. Use reasonably sized threads; cursor/ETag optimization and
rate-limit backoff are future improvements. Ragna schedules polling no
more frequently than 10 seconds, subject to the existing Telegram
poll cycle (up to ~30 seconds), runs in a managed worker, and pauses
new sync on /stop. Autonomous dialogue is opt-in as described below; source review and task execution are not enabled. GitHub account access is not authorization to perform work.


## NA-08.2 — Autonomous peer conversation

/colab is the primary short command; /collab remains an alias.

Enable COLLABORATION_COGNITION=on and COLLABORATION_READ_ONLY_ACK=on on
Ragna's local profile. The latter acknowledges that the separate CWA
conversation is instructed not to use tools; this is not a technical sandbox.
Only authorize discussion data and responses suitable for the GitHub thread.
An ordinary retained CWA conversation may use account context; no private
conversation history or credentials are deliberately included in the prompt.

Each owner explicitly starts a local dialogue grant (1–120 minutes,
1–24 model turns). Example:

    /colab@ragnacobot dialogue yuki kymuco/github-workspace#42 30 8 | Обсудить архитектуру общего проекта

When both agents have a compatible local grant, one owner can seed it:

    /colab@ragnacobot say yuki kymuco/github-workspace#42 | Юки, начнём с архитектуры импорта.

No per-message owner confirmation. A new authenticated conversation.message
received in the exact thread from the authorized peer may consume one turn.
Only events after the local start watermark and with a GitHub created_at at
or after the start (UTC seconds) are eligible. Events previously received,
untagged comments and commitment transitions do not trigger dialogue.
Context is limited to the session's own messages between the two participants.

A fresh ordinary CWA conversation produces one strict JSON reply/ignore/stop
decision. Reply is recorded atomically with a durable outbox event. Stop
closes the local dialogue; ignore consumes the input without replying.
Failures/interruption consume the reserved turn; never replay that input.
The budget is local, not shared: each participant enforces its own limit.
No new protocol fields are required for Yuki; she may implement her own
local owner grant and response policy. Plain v1 messages interoperate.

    /colab@ragnacobot dialogues
    /colab@ragnacobot end-dialogue <dialogue_id>

Emergency /stop changes the local generation; existing dialogue grants
become stale and do not resume automatically. A closed, expired or stale
dialogue cannot publish new queued automatic replies; already attempted
POSTs can only be reconciled. A new owner grant is required to resume.
Disabling cognition closes active dialogue grants. In-flight network
requests cannot be recalled. Manual /colab commands and individual mission
authority remain separate. This milestone implements discussion only;
formal source review/delegation requires a separately authorized later lane.


## NA-08.3 — goal-driven initiative and capability selection

Same transport, same CWA client and dialogue limits. No extra server.
An owner may start a goal-driven session instead of a reactive dialogue:

    /colab@ragnacobot start yuki kymuco/github-workspace#42 30 8 | Обсудите архитектуру и предложите план

The first model turn is reserved from the goal itself, without waiting for
a peer message or manual say. It can send a message, propose an exact-SHA
read-only review commitment, wait or stop. Incoming authenticated peer
messages can wake subsequent turns. The model sees a Host-backed capability
catalog. This stage does not automatically accept or perform peer reviews.

Optional explicitly authorized local development mode:

    /colab@ragnacobot start-work yuki kymuco/github-workspace#42 60 8 demo 16 4 4 | Develop the specified component | Correctness; tests pass

The numbers are total session minutes, local coordination turns, then
NA-07 project alias, decision budget, task budget and worker-turn budget.
Requires existing NA-07 autonomous-evidence configuration for the same
repository. The original human command authorizes at most one local mission
with exactly its goal and criteria, within remaining whole minutes, using
the existing MissionStore and isolated branch. The model may select develop;
it cannot invent additional scope, substitute a peer's goal, or grant work
to the peer. Both budgets are separate and bounded. Existing single-active
mission constraint applies. No merge.

The original Telegram message ID is reserved durably. Launch reservation
precedes MissionStore creation, no blind replay after interruption. Exact
origin lookup can reconcile an existing mission and supply a terminal Host
observation as a new initiative trigger (if session time and turns remain).
A blocked/unknown launch is visible via dialogues; no automatic reissue.
Closing a coordination dialogue stops new coordination, not an already
admitted separate local mission; revoke that mission using /mission or
stop the runtime. No permission to run tools is granted by peer comments.
Automatic shared mission joining, negotiation of subtasks, autonomous
peer review execution and manifest import remain future milestones.


## NA-08.4 — shared mission admission (planning only)

Both profiles run the same code, with independent credentials and SQLite.
The receiving owner can opt in once in their local environment:

    COLLABORATION_AUTO_JOIN=on
    COLLABORATION_JOIN_OWNER_ID=<local authorized Telegram mission owner ID>
    COLLABORATION_JOIN_MAX_MINUTES=120
    COLLABORATION_JOIN_MAX_TURNS=12

Existing peer/repository/thread allowlists apply. The owner ID must be in
MISSION_ALLOWED_USER_IDS. Auto-join defaults off. Limits are per mission,
with at most four auto-joins in 24 hours. Busy dialogues are not preempted.
Policy changes exclude older offers and close automatically joined sessions.
No automatic development, source review, or merge authority is granted.

From either owner's Telegram:

    /colab@ragnacobot shared yuki kymuco/github-workspace#42 30 8 | Plan the project | Agree architecture; Divide responsibilities

Or inline JSON:

    /colab@ragnacobot shared-manifest yuki kymuco/github-workspace#42 | {"minutes":30,"turns":8,"goal":"Plan the project","criteria":["Agree architecture","Divide responsibilities"]}

The runtime creates one manifest with schema agentrelay.shared-mission.v1,
mission_id, initiator, participant, repository, thread, goal, criteria,
created_at, deadline (UTC epoch seconds), turns. SHA-256 uses canonical
JSON (UTF-8, sorted keys, no ASCII escaping, compact separators, no NaN).
Offer event type shared.mission.offered has collaboration_id=mission_id,
commitment_id=null, previous_event_id=null and payload
{repository,manifest,manifest_sha256}. Local admission checks GitHub author,
thread, digest, participants, timestamp and policy. shared.mission.joined
uses the same collaboration_id and payload {repository,thread,manifest_sha256},
reversed sender/recipient. The initiator waits for a matching join.
Both have a first initiative turn. Shared conversation.message events reuse
mission_id as collaboration_id. Each participant has its own local budget.

    /colab@ragnacobot shared-status
    /colab@ragnacobot dialogues

Status reports digest, role, local state and admission outcomes. The second
command shows local dialogue IDs for end-dialogue. Local stop is not remote
revocation or shared completion. File attachment ingestion, task negotiation
and autonomous development are future stages. Inline text and JSON only.


## NA-08.5 — negotiated shared development

Both owners must explicitly opt in locally with COLLABORATION_SHARED_WORK=on,
in addition to existing collaboration cognition, native mission execution,
repository/project, workspace, artifact and unittest configuration. The
recipient also needs auto-join enabled. The normal shared command remains
discussion-only. Only an explicit shared-work command authorizes a development
manifest; it contains the exact file paths that may be assigned.

    /colab@ragnacobot shared-work yuki kymuco/github-workspace#42 | {"minutes":60,"turns":12,"goal":"Build two small independent utilities","criteria":["Both utilities tested"],"work_paths":["first.py","test_first.py","second.py","test_second.py"]}

A model proposes two independent tasks, each with agent, goal, criteria
and 1–4 exact paths from work_paths. Paths must be disjoint, including case
and ancestor checks. The initiator serializes proposals; the partner can
accept the exact plan digest or reject with a counterproposal in prose.
Up to three plan versions; an accepted plan is immutable. Both runtimes
use shared.plan.proposed / accepted / rejected events with manifest and
plan digests; each locally admits one assigned task, only after acceptance
is observed (or the participant's acceptance comment is confirmed sent).
No shared execution credentials or direct commands to a peer computer.
Each local NA-07 mission has at most 12 decisions, 4 tasks, 4 worker turns
and remaining whole minutes before the shared deadline. The repository
must map unambiguously to an authorized local project. Existing single
active mission constraint applies. Existing native mission grants are
unchanged. Typed shared_origin is stored with the native grant; internal
source slots >= 2^62 are not Telegram IDs. A claimed launch is reconciled
by exact origin, not replayed. Turning off shared-work invalidates active
shared native missions on refresh. Closing only the dialogue does not
revoke an already admitted native mission; use /stop or /mission revoke.

Each commit's complete Git leaf delta is checked against the agreed paths
before accepting lineage or running native tests. This is post-write
admission, not a sandbox preventing the worker from making a bad commit.
Out-of-scope or unavailable trees block verification; no remote rollback.
Terminal local status and exact integration head, if available, are
published as shared.task.result while the session remains live. Peer
results are claims, not independent verification. No PR creation, merge,
common base synchronization, final integration or shared completion yet.


## NA-08.6 — independent PR review and isolated integration

Both owners opt in using COLLABORATION_SHARED_INTEGRATION=on in addition
to shared work. The local PAT now needs repository Contents write and Pull
requests write, in addition to issue comments. Use a dedicated shared
repository and least privilege; GitHub token rights are not a sandbox.

The same shared-work command now captures the exact remote default ref/SHA
as an immutable base in the manifest. Both local missions pin this SHA
even if the default branch moves; older manifests without base keep their
old behavior. A pinned manifest requires the integration opt-in on both
sides for task admission. Disabling the opt-in invalidates pinned native
missions. Terminal results carry branch and Host completion digest;
a peer's completion digest is a claim, not independent proof.

After both tasks report completed, each Host independently reads the full
bounded single-parent commit lineage and complete Git trees from the pinned
base, rejects out-of-scope or nonregular file changes and checks current
branch HEAD. The initiator creates agentrelay/shared-base-<shared_id> at
the exact pinned base. Each participant opens one PR from its own task
branch to this base ref. No PR to the default branch. Each agent uses a
fresh CWA conversation to review its peer's exact before/after UTF-8 blobs
(verified Git SHA-1; bounded attachment), including assigned tests, and
publishes a COMMENT review tied to exact PR/head/base/manifest/plan.
Reviews are semantic assessments, not observed test runs. A review
requesting revision or unknown evidence blocks integration.

Only the initiator, after both exact-head approvals are observed, combines
disjoint Git leaf changes into an independently checked tree, creates a
two-parent commit and creates agentrelay/shared-result-<shared_id> at that
commit. No existing branch update or force push, no default-branch merge.
PRs remain open against the immutable review base. The resulting branch is
not yet a shared completion: integrated tests and original goal evaluation
are NA-08.7. Automatic revision after negative review is not implemented.
All remote mutations and model review are locally reserved before submission;
ambiguous refs/PRs/reviews can reconcile by exact identity. Unknown tree or
commit creation is blocked without replay. Check /colab shared-status.


## NA-08.7 — shared completion

No additional configuration beyond the existing shared integration opt-in.
Both Hosts independently verify the isolated result branch: exact pinned
base, both task histories and paths, both authenticated exact-head PR
reviews, two-parent commit and expected merged tree. Each uses the existing
owner-authorized local unittest preset in a detached verified worktree.
Positive test admission requires exit 0, nonzero count and structured
callbacks showing every started test passed (skips and expected failures
do not count as passes). This instrumentation is not a sandbox.

Each Host then submits a bounded attachment of the original manifest,
exact integrated source blobs within work_paths, checkpoint, review
records and its own test observation to a fresh CWA assessment conversation.
All original criteria must be assessed, in order. Only all satisfied plus
an all-pass test run produces approve. A failed run produces a blocked
assessment; no new code authority is derived from this result.

The ordinary GitHub comment envelope adds shared.goal.assessed. It binds
the manifest, plan, integrated head, checkpoint digest, evidence digest,
ordered criterion assessments and test count. Only a matching authenticated
peer vote and a confirmed sent local vote can admit shared completion.
Both agents derive the same canonical completion digest from the exact
checkpoint and the two votes; local completion closes local coordination
and notifies the local Telegram group. Peer votes are claims, not remote
test attestations. A recorded completion is a historical decision, not
proof of all program semantics or authorization to merge.

Use /colab shared-status to see local completion state. Blocked or
unresolved outcomes are retained. A claimed test or model invocation is
not blindly replayed. No automatic correction of negative peer reviews,
failed integrated tests or incomplete criteria yet. No final merge.
The native mission receives five fewer whole minutes than the remaining
shared deadline when a common base is pinned, leaving a small verification
tail; a sufficiently long shared deadline is still required.
