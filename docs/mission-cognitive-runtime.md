# Durable native mission planning and first result review

Extends the common cognition ledger to mission.observe and mission.review.
Opt in with CWA_MISSION_COGNITION_MODE=durable-high on an existing native
GPT-6.2 Thinking High mission profile. Legacy remains the default, and the
Protected Gateway retains its existing isolation and transport.

The durable intent binds the exact mission snapshot, original claim (including
the review event), wire prompt, control generation and original chat route.
The continuation contract binds the registered mission conversation ID;
the CWA dispatch callback binds the attached parent and new submitted user ID.
Canonical verification and opt-in stalled-stream reconciliation are required
for continuing chats. Fresh chats use canonical verification without the
stalled-stream observer.

Conversation IDs may recur only for the registered mission lane. New user and
assistant IDs are unique across the common ledger; a tracked parent can be
reused only as an earlier assistant message in that same mission chat.
The first fresh chat is registered after the receipt commit, not before.
If registration already succeeded before restart, restore the original intent
rather than issuing a continuation. Existing fresh intent serialization is
unchanged.

Restart recovery is local only for saved receipts; original decision budgets,
mission authority, checkpoint checks, native worker lock and Host finish
transactions remain authoritative. If the exact mission snapshot has changed,
recovery rejects rather than guessing. A missing receipt after dispatch is
ambiguous and interrupted, never resent automatically. Saved raw content is
private.

The initial and first-review paths are included. Accumulated/native-task
review, continuation preview, explicit format recovery and collaboration are
not migrated to durable receipts by this change. No new execution or
completion permission, no remote cancellation or server-side tool isolation.
