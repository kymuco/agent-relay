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

NA-09.2b will add bounded independent cognition for interpretation and
explicit admission, with source binding, stale-return protection and
recovery. NA-09.4 owns actual live steering and application.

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
