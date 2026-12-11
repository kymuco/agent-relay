# Factory-10.1c — Source-grounded autonomous planning

Status: draft implementation, controlled regressions; no live acceptance.
The preceding 10.1b trial used a manually supplied graph. On 2026-12-11
two independent accepted missions ran under one standing parent in 489 s
from first admission to second formal completion; the operator subsequently
reported both tasks accepted, no_ready_tasks, and revoked the grant.
This is evidence of dispatch, not autonomous planning or integration.

## Narrow implementation

Reuse ProjectPlanning, ProjectAgencyPlanning, ActivityRuntime and the
existing protected Gateway. The prior planner received metadata and history
but not exact file bodies or the immutable Gateway scope. A protected agency
plan now binds the exact registered owner scope into its claim; the parent
must authorize that same scope and planning. The Host reads the pinned
root and existing regular text files via fixed GitHub queries, verifies the
repository, tree and blob identities, rechecks the root and live claim, and
records the bounded snapshot before model egress. A read is not authority.
The proposed plan must echo both request and source digests and pass scope,
path independence and graph validation in the existing atomic return
transaction. Legacy nonprotected planning remains unchanged. Manual
planning remains metadata-only. No new grants or automatic permission
migration, dependency composition, remote ref advancement or auto-merge.

The initial slice deliberately reads at most eight existing scoped files,
48,000 serialized UTF-8 bytes, at most 64 trees. No symlinks, new files,
arbitrary paths, binary or truncated source, external links, or arbitrary
queries. Existing source bytes are stored in a local receipt and supplied
to the protected temporary proposal transport under the existing source
egress ACK. No credentials or source text are logged. Temporary-chat
tool isolation remains a deployment assumption, not provider attestation.
An interrupted/failed plan is not replayed; the existing opportunity and
standing-budget rules apply. A model may return no_change when nothing
useful remains. Its interpretation is not independent semantic proof.

Because the base ref stays frozen, model-generated tasks must be
dependency-free and cannot overlap another task's paths, even a cancelled
or accepted isolated result; revisions retain their exact paths. This is
a conservative acceptance slice, not a general dependency planner. A
successful proposal is only metadata; the preexisting child admission,
root read, branch, CI and completion gates still govern effects.
Existing mixed-grant planning priority is unchanged pending measurements.

## LIVE trial (warm, same fixture, fresh objective)

Stop both Hosts. Use the existing 10.1b protected trial launcher (no peer
or persistent Personality, no active historical grants). Check local
regressions and CI before starting:

```powershell
git fetch origin feat/factory10-1c-scoped-planning
git switch --detach origin/feat/factory10-1c-scoped-planning
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_project_gateway_planning.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_project_planning.py" -v
.\.venv\Scripts\python.exe .\tools\factory10_standing_trial.py
.\.venv\Scripts\python.exe .\tools\factory10_standing_trial.py --launch
```

Read the existing demo project's gateway-scope-show. It must still be
the exact repo ID 1484487726, ref refs/heads/fixture/pa01-continuous-v1,
SHA 704cfb38ab5b2d35f80dd420a00dfafdba79b8e8, tree
e8d49a6944e7bbbd5d35673c35cf41ac522dd232 and paths pa01_clamp.py,
pa01_squares.py. Do not reset the scope or old journals.

Register one new goal, with no task graph edits (replace PROJECT_ID):

```text
/project@ragnacobot objective PROJECT_ID | Inspect the two authorized source files and independently identify useful maintainability improvements. Make only justified independent changes, or stop if none remain. | Preserve public APIs and behavior for built-in integers and finite integer iterables; Each isolated result must change only its assigned authorized source and pass pinned CI; Do not invent work or repeat accepted tasks
```

Inspect the new objective's tasks (expect revision 0, zero tasks), then
explicitly grant the same scope with planning included:

```text
/project@ragnacobot agency-gateway-stand OBJECTIVE_ID SCOPE_SHA256 plan
```

No owner-supplied plan, /execute, /mission or subsequent task command.
Observe the initial planning admission, the verified source log, plan
status, task graph, child admissions and exact GitHub/Host evidence.
The existing scheduler may plan again on each terminal mission signal.
Report no_change, failures, budget blocks and incomplete trials honestly.
The two tiny source files have plausible independent simplifications,
but the model chooses its own useful tasks. Require at least one
source-grounded useful accepted task for a positive autonomy trial;
two distinct accepted tasks without per-task input strengthen the result.
A no_change from the initial empty graph does not prove productive
autonomy. Inspect reasons instead of forcing work. No output on the
fixture is presumed before independent verification.

Record each planning request ID and source digest, observed model turns,
first admitted mission, exact commit/branch and CI run, completion,
task readiness and opportunity preview. Stop on unauthorized effect,
duplicate admission, failed scope verification or unexpected mutation.
When idle, revoke the trial grant and stop Host. The frozen source and
isolated result branches are not a continuously updated working tree.
Natural-language authority setup, broader source discovery, dependent
tasks, autonomous root advancement and on-demand peer assistance are
separate milestones.
