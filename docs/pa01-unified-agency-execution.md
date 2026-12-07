# PA-01 — Unified Agency Execution

## Direction

The existing NA-09 Project Kernel, Intent Inbox, Task Graph and Agency
scheduler remain the durable control plane. MissionStore and the
protected Gateway remain execution internals. One standing project
authorization should eventually permit a continuous sequence of bounded
child operations; normal user conversations and project sources drive
planning rather than requiring per-task commands.

Current incompatibilities:
- Agency automatic grants require local artifact/unittest settlement;
  protected profiles intentionally expose no local unittest project set.
- MissionGateway._derive and the remote evidence/completion lanes admit
  shared-origin missions, not agency-origin children.
- Project tasks previously had no exact writable path subset or pinned
  repository/root contract. Neither a task description nor a model plan
  can establish those privileges.
- Task acceptance currently requires local-evidence completion. A remote
  completion needs its own exact projection and cannot be interpreted
  as a local unittest result.
- Accepted graph dependencies do not prove that their Git revisions
  have been composed. Never silently start a dependent task from an
  unchanged original base.

## PA-01a — durable scope and task contract (no execution)

New ProjectGatewayScope lives in the existing ProjectKernel journal.
The owner-only bootstrap metadata command is
`/project@BOT gateway-scope PROJECT_ID | JSON` with:
```json
{"repository_id":99,"base":{"ref":"refs/heads/main","sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},"base_tree":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","paths":["a.py","src/b.py"]}
```
Use the actual configured remote project ID and actual root; these are
example values, not a live registration. Requires Project Agency and
the exact configured protected remote evidence route, including CI and
artifact profile. This command stores an immutable initial scope and
source receipt. It does not create a grant, check Git, launch a task,
or authorize any external mutation. `gateway-scope-show PROJECT_ID`
shows the metadata and current configured route match, even while paused.
No automatic root advance, no scope expansion or migration of old grants.

Task graph add/revise operations accept optional `gateway_paths` metadata
with exact case-sensitive paths, validated by the existing Gateway path
rules. An omitted field on revision preserves the prior scope; no
implicit unscoping. This is a task request, never a grant. Scoped tasks
are excluded from existing local agency discovery, atomic child creation
and manual task binding until the dedicated remote route is admitted.
Existing unscoped tasks and grants retain their existing semantics.

Internal preview_task binds current graph revision/fingerprint, exact
owner/project/repository, selected route ID, root and task path subset.
It denies holds, paused projects, mapped shared origins and dependencies
whose actual Git composition is not established. root_observed and
execution_authorized are always false. Later admission must verify Git
objects, bind the scope digest in an explicit new parent authority and
recompute the candidate transactionally. No new scheduler or worker.

## Next implementation slices

1. PA-01b: immutable remote parent authority and exact atomic child
   admission, with live route/owner/task/root revalidation and no local
   fallback. Read Git identity independently before mutation; fail
   closed on changed route, base, path, grant, generation or task.
2. PA-01c: agency-specific Gateway binding and remote evidence,
   goal/completion and result projection. Preserve exact legacy/shared
   contracts; no fabricated local tests or semantic certification.
3. PA-01d: scheduler settlement and successive isolated tasks with
   explicit provenance of prior branch results. Initial acceptance:
   two independent ready tasks, one parent authorization, no additional
   manual mission commands; real CI and accepted graph transitions.
   Dependent work requires an independently verified composition policy.
4. PA-02 onward: non-expiring revocable project authority, natural
   intent, project sources, parallel slots and scheduling priorities.

PA-01a is a preparatory seam, not a live continuous-execution milestone.
Existing expiry and single-slot behavior remain unchanged. Full CI and
live acceptance are separate from controlled journal fixtures.


## PA-01b — atomic remote child admission (internal contract)

The existing allowance ledger supports an explicit new
`project.gateway-standing-authority.v1` type, referencing the immutable
project scope digest and the distinct `mission.create_gateway_isolated`
effect. It must be created with continuous activity enabled, a nonzero
mission allowance and a current trusted `agency_gateway_projects`
projection of exact (alias, repository, numeric repository ID) tuples.
Old authority records are never widened; an absent capability cannot
be inferred from a configured ordinary local test project.

The existing OpportunityDiscovery and ActivityRuntime now accept this
typed remote parent in controlled fixtures. Only ready, dependency-free
tasks with exact paths within the recorded project scope qualify. The
same immediate transaction reserves the existing debit, creates the
ordinary immutable MissionStore grant and binds the exact task. The
child carries the scope digest, repository ID, base ref/SHA/tree and
exact task paths in `agency_origin.gateway_contract`. Creation and
local refresh revalidate parent/debit, scope receipt, task, route and
generation; revocation, pause and task fences remain in effect.
The existing base pin refuses any different root for this child.

`GitHubReadAdapter.project_root` independently checks the numeric
repository identity, pinned commit/tree and current root ref via the
fixed read-only SCOPE query. It checks the permission callback before
and after the query and returns a non-authorizing observation. No
remote ref lock or guarantee about concurrent external actions.

**Activation fence:** the production Host does not populate
`agency_gateway_projects` in PA-01b. No new owner command exposes this
parent type, no protected model dispatch is enabled for these children
and MissionGateway still rejects agency-origin missions. The legacy
worker invocation explicitly denies the remote child even in fixture
policies. This is a completed local admission seam, not working live
remote execution. PA-01c must connect fresh root observation,
Gateway binding and remote settlement before enabling the route.
No test fixtures are live repository observations.

Tests: test_project_gateway_scope.py and
test_project_gateway_admission.py cover journal scope/replay, scoped
authority, exact child creation, one debit, rollback, stale path and
route, revoke, pin mismatch, legacy/unfinished Gateway worker denial
and the independent fixed-query observation. Existing bounded
deadlines and one native mission slot remain until later PA stages.


## PA-01c — protected execution and remote result projection (controlled lifecycle)

The existing MissionGateway has a separate explicit agency enablement
seam, default false. A valid child derives the same immutable Gateway
binding as the shared lane, with exact parent/debit, task fingerprint,
repository ID and root/path contract checked in the original journal
transaction. Shared-origin local and remote guards remain mandatory on
their own lane and are not substituted for agency authority.

Each agency mutation submission requires a fresh read-only project root
observation, valid for at most 30 seconds and accompanied by live local
authority checks. No network I/O under the write or control lock. A
changed, missing or unconfirmed root blocks submission. This is not a
remote lock, and cannot exclude unrelated concurrent changes. Source
reads use the existing immutable commit and exact path scope.

The remote checkpoint, acquisition, goal and completion lanes now
recognize typed agency children separately from shared origins. They
retain the complete Gateway operation receipts, exact snapshot/delta,
source blobs, matching cloud CI and model assessment requirements. The
agency lane requires the v2 goal contract; no legacy v1 reassessment is
available to new agency children. Formal completion continues to require
a fresh Host observation of the remote head and pinned base ref.
Remote completion and exact task acceptance use the same transaction.
Historical project context includes a bounded assessment summary and
isolated result branch/SHA; no invented local unittest output and no
claim that the result is already integrated into the base.

The new test_project_gateway_lifecycle.py exercises real local journals
from automatic admission through controlled Developer and remote CI
observations, remote assessment and completion, then task acceptance.
Negative cases cover a changed root, revocation during root read, wrong
completion head and revocation before completion. External observations
are fixtures, not live network or model evidence.

**Activation remains off.** PA-01d must wire the production capability
projection, explicit scoped parent consent, trusted initial root read,
and automatic blocked-result settlement. It must demonstrate successive
independent tasks before any live claim of continuous execution. No
automatic merge, dependency composition, permanent authority, or
multiple Developer slots yet.


## PA-01d — explicit Host activation and consecutive tasks

The experimental protected profile can now enable the agency lane via
`GATEWAY_AGENCY_ACK=on` (default off). It requires
`PROJECT_AGENCY=on`, `PROJECT_AGENCY_RUNTIME=on` and
`PROJECT_AGENCY_SETTLEMENT=on`, in addition to their existing kernel,
intent, planning, knowledge and fence prerequisites. No existing grant
is automatically converted. The Host projects exact repository IDs only
when its protected route, cognition, CI and artifact capabilities match.

One new owner-only bootstrap command:
`/project@BOT agency-gateway-run OBJECTIVE_ID MINUTES PLANS MISSIONS SCOPE_SHA256`.
This explicitly binds a new bounded allowance to the registered project
scope. The command does not directly start a worker. The existing
scheduler selects eligible tasks on subsequent ticks. PA-02/03 will
replace the finite activity allowance and routine command interaction;
this bootstrap command is only an initial acceptance interface.

The worker obtains the exact current root ref/commit/tree through the
trusted Gateway adapter before pinning the base. The mutation gate reads
the root afresh before each submission. No fallback to local or opaque
developer execution. Existing remote evidence and formal completion
consume the result, project it into the graph atomically and return the
slot to ActivityRuntime. Conclusive blocked completion, failed remote
assessment and other explicit terminal conditions can release the slot
without task acceptance, new permission, replay or refund. Uncertain
observations are never treated as success; ambiguous readiness waits
for its existing deadline.

Controlled sequential lifecycle regression: two independent tasks
with distinct exact paths, one parent allowance, two distinct mission
IDs/branches, two accepted results, and no extra owner input between
the tasks. Also test that a blocked completion can release the slot to
the next task without accepting the first.

Live acceptance still requires a clean, CI-green baseline containing
two independent changes that each pass the pinned CI separately. Do
not reuse the old red-base addition fixture for a second unrelated
branch; that would test the wrong hypothesis. Start one Host with
explicit owner consent and no preexisting active mission. Use
`gateway-scope`, a graph containing two scoped dependency-free tasks,
then one `agency-gateway-run` allowance (zero planning calls for the
controlled execution acceptance, two mission admissions). Inspect both
independently verified Git branches, exact CI and task acceptance;
do not merge either automatically. No actual live experiment is
claimed by the controlled tests. The current scope and bounded grant
are not permanent authority, and accepted isolated branches are not
composed changes in the base.
