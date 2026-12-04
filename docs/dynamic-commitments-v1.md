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
