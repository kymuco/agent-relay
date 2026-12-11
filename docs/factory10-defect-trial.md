# Factory-10.1d trial B — new objective pin, unchanged protected route

## Reason

The original protected profile route is sticky and the project scope is
immutable. Do not rewrite the old root, change its path list, duplicate
the repository under another route alias, or reset the journal. Instead
a fresh objective can receive its own explicit immutable scope under
the same persistent project, repository ID and configured Gateway.

The new owner command is metadata only. No grant or work is created.
An objective pin requires the original project receipt and exact
selected protected route. It is allowed only before any task, graph
revision, steering, planning request, mission link or grant, even
revoked. Shared commitment mappings are excluded. The exact owner
receipt and project default digest are checked on every resolution;
an invalid override never silently falls back to the default. A
pinned objective cannot start a legacy unscoped agency grant.
Existing objectives still resolve their original project scope.
The planner and child contract resolve the same objective pin.
Actual GitHub root/source verification remains mandatory.
No changes to sticky route, authority limits, mutation, CI,
settlement, historical grants or previous project scopes.

## Prepared fixture

Repository kymuco/agentrelay-gateway-sandbox (ID 1484487726).
Ref refs/heads/fixture/factory10-defects-v1.
Commit 6ebfaccbec8fb856731655e950c169ae2cd68d79.
Tree 75f48b0b23268768f8cc17538e780f30618f9492.
Two independent defective modules: reservation_intervals.py and
stock_allocation.py. No reference repair published.
Baseline push CI 48845849772: 17 tests, 6 expected failures (including
subtests); all 9 pre-existing tests passed. Local reference checks:
3/3 interval-only, 5/5 stock-only, 8/8 combined. Isolated CI runs
original tests plus the changed module's contract; it is not
combined integration evidence. Verify exact parent, one changed source,
unchanged tests/workflow and pinned CI for each result.

## Operator protocol

Revoke previous standing grant c1eae956c2c649989c2bcf1c2f0ad8e8 if
not yet revoked, then stop both Hosts. Preserve journals and all
configuration. Check CI and local tests.

```powershell
git fetch origin feat/factory10-1d-objective-scope
git switch --detach origin/feat/factory10-1d-objective-scope
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_project_gateway_objective_scope.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_project_gateway_scope.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_project_adaptive_planning.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_factory10_standing_trial.py" -v
.\.venv\Scripts\python.exe .\tools\factory10_standing_trial.py --defects --launch
```

Create fresh objective under the already registered project:
```text
/project@ragnacobot objective 19c12941cf33488aa29c8e77359537b4 | Inspect the authorized booking and inventory modules and correct all genuine violations of their documented contracts. Identify independent fixes yourself and stop when no justified work remains. | Preserve public APIs and input validation; Each mission changes exactly one authorized source file and passes its pinned independent contract and existing CI; Do not edit tests, workflow, other files, or repeat accepted work
```

Confirm graph revision zero and register the explicit new scope
(substitute the returned objective ID):
```text
/project@ragnacobot gateway-objective-scope OBJECTIVE_ID | {"repository_id":1484487726,"base":{"ref":"refs/heads/fixture/factory10-defects-v1","sha":"6ebfaccbec8fb856731655e950c169ae2cd68d79"},"base_tree":"75f48b0b23268768f8cc17538e780f30618f9492","paths":["reservation_intervals.py","stock_allocation.py"]}
```
Read gateway-objective-scope-show OBJECTIVE_ID and verify the exact
owner receipt and root metadata. Only then use
agency-gateway-stand OBJECTIVE_ID NEW_SCOPE_SHA plan. Do not reuse the
old project scope digest. Do not create manual tasks. Budget remains
profile-wide; if insufficient, record resource waiting, not deadlock.

Acceptance: two independently useful single-file fixes, both Host
accepted, no intervening plan after first positive settlement, final
plan no_change, no_ready_tasks. Record time, admissions, actual commits
and CI, and any network recovery. Do not fabricate a second task or
infer integrated results. Revoke after observation.
