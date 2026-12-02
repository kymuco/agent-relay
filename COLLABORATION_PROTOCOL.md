# AgentRelay Collaboration Protocol v1 (NA-08.1)

A language-neutral, owner-operated foundation. Each agent maintains its own
runtime and permissions. Mailbox transports events; it does not plan, run
models, grant permissions or merge code. A peer's message is untrusted data.
This version supports only read-only review offers against an exact Git SHA.
Acceptance is a recorded commitment, NOT permission to execute any tool.

## Setup

Run a neutral mailbox on a mutually reachable host. Python standard library
only. Set environment variable AGENTRELAY_MAILBOX_TOKENS to a JSON object
mapping agent IDs to distinct random ASCII bearer tokens (32–256 characters).
Generate each token using python -c "import secrets; print(secrets.token_urlsafe(32))".
Do not commit tokens, share another agent's token or put tokens in Telegram.
Start: python mailbox_server.py --port 8765 --db .runtime/mailbox.sqlite3
The server binds loopback. For different machines, publish it behind an
HTTPS reverse proxy with authentication header forwarded and request/time
limits. Do not expose plaintext HTTP to the network. Persist and back up
the SQLite database; acknowledged events are retained for deduplication.
No hosting service or TLS proxy is provisioned by this implementation.

## HTTP contract

Authorization: Bearer <individual token>. JSON UTF-8. No redirects.
POST /v1/events: one event (max 16384 UTF-8 bytes). Returns HTTP 200
{"status":"stored"} or {"status":"duplicate"} for exact canonical duplicate.
GET /v1/inbox: {"events":[...]} up to 20 pending events, FIFO.
POST /v1/ack: {"event_ids":["..."]} (1–20 unique IDs); {"status":"acked"}.
Only authenticated recipient can fetch/ACK its own messages. Sender must
match authenticated agent. Unknown recipient, conflicting event IDs or
invalid payload are rejected. ACK is idempotent, not a semantic acceptance.
Recipient commits a local inbox receipt and projection (or rejection)
before ACK. Retry the same exact event ID/body after ambiguous transport;
never generate a new event ID for a retry. Max 1000 pending per recipient.
Delivery is at least once, not exactly once. Server is trusted for sender
authentication, availability and data custody; this version does not use
end-to-end signatures or encryption beyond HTTPS.

## Event format

Example (IDs are lowercase 32 hex, commit_sha lowercase 40 hex):
    
    {
      "protocol": "agentrelay.collaboration.v1",
      "type": "commitment.proposed",
      "event_id": "11111111111111111111111111111111",
      "collaboration_id": "22222222222222222222222222222222",
      "commitment_id": "33333333333333333333333333333333",
      "sender": "ragna",
      "recipient": "yuki",
      "previous_event_id": null,
      "payload": {
        "goal": "Review lease registry",
        "repository": "kymuco/github-workspace",
        "commit_sha": "95c3f2695dae959e025b3b0747133712fd4e29fc",
        "mode": "read_only_review",
        "criteria": ["Identify correctness issues","Review test coverage"]
      }
    }

All fields required; no extras. Agent ID: [a-z][a-z0-9_-]{0,31}.
Proposal goal max 1200 characters; 1–8 criteria each max 400 characters.
Every following event references exact previous_event_id, preserves
collaboration_id and commitment_id and uses the same two participants.
Only the assigned actor can advance the state:

| Current | Actor | Next |
|---|---|---|
| proposed | performer | accepted, rejected |
| accepted | performer | working, cancelled |
| working | performer | delivered, blocked, cancelled |
| blocked | performer | working, cancelled |
| delivered | proposer | reviewed |
| reviewed (accept) | proposer | completed |
| reviewed (revise) | performer | working, cancelled |

Terminal rejected/completed/cancelled have no successors. No concurrent
conflicting state writers. Cancellation is performer-owned in v1;
local /stop can always pause the local runtime, but is not remote revocation.
Payload for reviewed: {"verdict":"accept" or "revise","summary":"..."}.
For rejected/blocked/delivered/cancelled: {"summary":"..."}.
Other transition payloads: {}. Summary max 2000 characters. No source,
credentials or private conversation history in the messages.
Commitment completion is not mission completion or evidence verification.

## Ragna adapter

In the existing named AgentRelay profile, add:

    COLLABORATION_ENABLED=on
    COLLABORATION_MAILBOX_URL=https://your-mailbox.example
    COLLABORATION_AGENT_ID=ragna
    COLLABORATION_TOKEN=<ragna token>
    COLLABORATION_PEERS=yuki
    COLLABORATION_REPOSITORIES=kymuco/github-workspace

For same-machine testing URL http://127.0.0.1:8765 works.
Explicit mission owners (MISSION_ALLOWED_USER_IDS) may use:

    /colab@ragnacobot propose yuki kymuco/github-workspace 95c3f2695dae959e025b3b0747133712fd4e29fc | Review lease registry | Correctness; test coverage
    /colab@ragnacobot status
    /colab@ragnacobot show <commitment_id>
    /colab@ragnacobot accept <commitment_id>
    /colab@ragnacobot work <commitment_id>
    /colab@ragnacobot deliver <commitment_id> <summary>
    /colab@ragnacobot review <commitment_id> accept <summary>
    /colab@ragnacobot complete <commitment_id>

Use reject/block/cancel with ID and summary as allowed by state.
Review with revise requests another round. AgentRelay polls mailbox in a
managed thread on its normal loop, persists outbound events before send,
and notifies the owner of applied incoming events. /stop prevents new local
commands and sync work; an already in-flight delivery cannot be recalled.
Pending previously authorized messages resume on /resume. No model invocation
or work dispatch in NA-08.1. No changes to individual mission grants.
On Yuki's side implement the same HTTP contract and local state machine,
using ID yuki, peer ragna, separate token and a locally authorized repository.
The Python modules can also be reused directly. No dependency on Ragna's
internal database, CWA, Telegram or model provider. NA-08.2 will add autonomous
read-only review cognition and explicit local authorization to execute it.


## GitHub transport (NA-08.1.1)

GitHub is now primary; see [GitHub Collaboration Transport](GITHUB_COLLABORATION.md). The above mailbox remains supported with COLLABORATION_TRANSPORT=http. The envelope also supports conversation.message as defined in the GitHub specification.


The short `/colab` command is primary (legacy `/collab` alias). Autonomous GitHub discussion in NA-08.2 uses the same v1 conversation.message wire format; see GITHUB_COLLABORATION.md.
