# Factory-10.1d — Adaptive planning efficiency

## Observed 10.1c baseline (2026-12-11)

Objective 6c8fdadf9d0c44788f54b112d467ed65 started with zero tasks.
One standing plan+mission grant ed2b0365dd204fc6bca0ed00d25c5ac5.
Observed four planning admissions (21:21:45, 21:24:47, 21:27:50,
21:30:21) and two independently verified accepted missions
(ff62b676b954dade1344a4ed440bf5e6ed6c4931 and
af7d6d0e0baa6540998a7b0cde14c17c64852ba8). Elapsed from first planning
admission to final completion 669 s. Both tasks added docstrings only.
At final observation both graph tasks accepted, no_ready_tasks. The
fourth plan returned no_change while the second task was still open.
The old grant must be explicitly revoked before the next live launch.

Code inspection identifies the trigger: project knowledge includes
recent worker ledger observations even for active missions. Prior v1
planning signal hashed the entire knowledge view, independently of the
mission's terminal lifecycle. The log alone does not prove why every
admission fired. We do not count a reservation as a confirmed model
response or infer a speedup from different tasks.

## Change

Scoped planning uses a versioned v2 signal: owner direction, steering,
classified/recent intents, owner graph revision, owner notes, exact
Gateway scope and settled objective results. Intermediate worker
observations and advisory consolidation remain available in the exact
planning context but are not standalone wake signals. Non-scoped v1
planning is unchanged.

A scoped standing mixed grant defers planning while its own mission is
active; explicit owner steering, pause, stop and revoke retain their
existing fences. A new direction after settlement still requires an
admitted plan, even if another task is ready. Other objectives may use
their normal scheduler lanes; exact context checks still fail closed
when concurrent observations invalidate a claim.

After a positive settlement the scheduler can retain the latest
successful plan only if all these checks pass in the current journal
snapshot: same standing grant/debit and scope; exact saved plan and
source receipt; unchanged direction; previously linked mission history
unchanged; every new linked mission formally completed; graph revisions
since the plan are exclusively matching Host acceptances of those
children. The next task must independently pass the existing readiness,
path, fingerprint, duplicate, admission and budget checks. If no
admissible task remains, offer a final planning assessment. Failures,
unknown/missing receipts, changed directions, unrelated graph revisions
or uncomposed tasks do not qualify. The bounded history proof is capped
at 256 linked missions; beyond that use conservative replanning, not
truncated evidence. No scope or authority changes, no auto-merge, no
new mission acceptance rule. The plan continuation is re-evaluated in
the existing admission transaction; there is no new durable ticket.
A new v2 context does not reinterpret an old v1 plan as a valid carry
basis. In-flight old claims may go stale on upgrade; use idle preflight.

## Live trial A: comparable repeat

First revoke the 10.1c grant in the old Host:
```text
/project@ragnacobot agency-revoke ed2b0365dd204fc6bca0ed00d25c5ac5
```
Stop both Hosts, preserve all journals and scope. Use branch
feat/factory10-1d-adaptive-planning and check CI and local regressions:

```powershell
git fetch origin feat/factory10-1d-adaptive-planning
git switch --detach origin/feat/factory10-1d-adaptive-planning
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_project_adaptive_planning.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_project_gateway_planning.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_project_agency_runtime.py" -v
.\.venv\Scripts\python.exe .\tools\factory10_standing_trial.py
.\.venv\Scripts\python.exe .\tools\factory10_standing_trial.py --launch
```

Use the unchanged protected fixture and the same natural goal and
criteria as 10.1c, but create a fresh objective. Verify revision zero
and no tasks, then issue agency-gateway-stand OBJECTIVE_ID SCOPE_SHA256
plan. No manual task JSON or execution commands. Do not force the model
to generate two tasks just to match a metric.

If the model produces two valid independent tasks and both settle
positively, expect two planning admissions (initial and final), two
missions, and an Adaptive planning approved-plan continuation log for
the second mission. No planning between work result and formal
settlement. If it chooses other useful work, report actual outcome
without claiming matched work. Inspect plan-status for final no_change,
tasks, opportunities, agency-show (lifetime used counts vs rolling
remaining), exact commit diffs and CI runs. Final no_change plus no
candidate confirms idle; a budget block is not idle. Revoke after trial.

Compare elapsed time, number of planning admissions and actual completed
responses, useful task changes, admitted missions, quality, unexpected
retries and owner interventions. A 4-to-2 admission reduction is the
controlled target, not a guaranteed 50% cost or latency reduction.

## Live trial B: substantive defects

Not included in trial A. The existing owner scope and root are immutable.
Use a separate explicitly authorized protected fixture with independent
real defects and independent tests, not a changed old scope or permissive
fallback. Compare quality and idle behavior before moving to Shared Work.
