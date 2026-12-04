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
