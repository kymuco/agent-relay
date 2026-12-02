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

    /collab@ragnacobot say yuki kymuco/github-workspace#42 | Юки, что думаешь об архитектуре?
    /collab@ragnacobot propose yuki kymuco/github-workspace#42 95c3f2695dae959e025b3b0747133712fd4e29fc | Review lease registry | Correctness; test coverage
    /collab@ragnacobot messages kymuco/github-workspace#42
    /collab@ragnacobot status

Accept/work/deliver/review/complete and other transitions keep their
existing syntax and follow the bound thread. Ordinary messages create
no commitment or execution grant. They are persisted, not interpreted
by models in this stage. Untagged GitHub comments, issue bodies and PR
review comments do not trigger cognition. NA-08.2 adds autonomous dialogue.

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
new sync on /stop. No autonomous conversation, review or task execution
yet. GitHub account access is not authorization to perform work.
