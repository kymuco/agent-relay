# Factory-10.1b — Protected standing-authority baseline

Status: prepared trial, not live acceptance. Reuse PA-01/02, no new runtime.
LIVE-14 (#20) had two accepted independent tasks under a bounded grant;
LIVE-15 (#22) had two of three accepted under a standing grant, idle restart
and revocation. The first LIVE-15 attempt was not Host accepted. This
trial is a current-head regression, not a claim of autonomous planning.

## Fixture and boundary

Use existing protected alias demo, repository kymuco/agentrelay-gateway-sandbox
(ID 1484487726). The independently observed fixture ref
refs/heads/fixture/pa01-continuous-v1 points at
704cfb38ab5b2d35f80dd420a00dfafdba79b8e8, historical tree
e8d49a6944e7bbbd5d35673c35cf41ac522dd232. The baseline was green in LIVE-14.
Recheck current root/CI and scope; do not move any remote ref. The two
independent source files already exist. This is a warm repeat with a new
objective and new isolated mission branches; not a fresh A/B comparison.
Do not use live09's Native direct route. No change to sticky Gateway mapping,
owner receipts, historical grants, CI, tests, main or old branches.

Stop both Hosts first. Run from AgentRelay checkout:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_factory10_standing_trial.py" -v
.\.venv\Scripts\python.exe .\tools\factory10_standing_trial.py
.\.venv\Scripts\python.exe .\tools\factory10_standing_trial.py --launch
```

Preflight uses the existing Ragna profile and read-only journal, checks the
exact remote ref, rejects unresolved work/active missions and all unrevoked
standing or unexpired parent grants. A temporary empty dotenv contains no
credentials; process environment is derived from the existing profile.
Peer activity, opaque Native workers and trusted Personality are disabled
only for this launch. Project infrastructure is enabled, but no new
authority is created until an owner command. Intent cognition must be
configured for the existing planning dependency; the grant below excludes
planning. Preflight checks are not proof of a successful Host startup or
an external provider sandbox. If blocked, inspect existing state; do not
delete journals, weaken guards or switch to Native.

## Owner bootstrap (Telegram)

First send /project@ragnacobot help and /project@ragnacobot list.
Use the existing demo project ID; do not register a duplicate alias.
If absent, register demo using the existing explicit register syntax.
Read /project@ragnacobot gateway-scope-show PROJECT_ID. The recorded scope
must match the exact protected fixture, root, tree and both paths. If
no scope exists, the owner may explicitly record:

```text
/project@ragnacobot gateway-scope PROJECT_ID | {"repository_id":1484487726,"base":{"ref":"refs/heads/fixture/pa01-continuous-v1","sha":"704cfb38ab5b2d35f80dd420a00dfafdba79b8e8"},"base_tree":"e8d49a6944e7bbbd5d35673c35cf41ac522dd232","paths":["pa01_clamp.py","pa01_squares.py"]}
```

Do not overwrite an existing conflicting scope. Record the returned
scope SHA256 (or the exact scope digest displayed by scope-show).

Create a fresh objective (replace PROJECT_ID, not a historical objective):

```text
/project@ragnacobot objective PROJECT_ID | Factory-10.1b: two independent protected refactors | Clamp preserves integer behavior and invalid-bound error; Sum squares preserves finite integer iterable behavior; Each isolated result changes only its assigned source and passes pinned CI
```

Replace OBJECTIVE_ID with the returned ID. Register two ready tasks:

```text
/project@ragnacobot plan OBJECTIVE_ID | {"base_revision":0,"ops":[{"op":"add","key":"clamp","title":"Refactor clamp","description":"Simplify clamp for built-in integers using min and max after preserving the invalid-bound check. Change only pa01_clamp.py.","criteria":["Preserve signature, integer boundary and equal-bound behavior","Preserve ValueError for minimum greater than maximum","Pinned CI passes; only pa01_clamp.py changes"],"priority":80,"depends_on":[],"gateway_paths":["pa01_clamp.py"]},{"op":"add","key":"squares","title":"Refactor sum of squares","description":"Express sum_squares as a sum over a generator; preserve behavior for finite iterables of built-in integers. Change only pa01_squares.py.","criteria":["Preserve signature, integer results, empty and iterator behavior","Pinned CI passes; only pa01_squares.py changes"],"priority":70,"depends_on":[],"gateway_paths":["pa01_squares.py"]}]}
```

Check /project@ragnacobot tasks OBJECTIVE_ID: two ready tasks.
Only the owner then grants standing permission for this exact scope:

```text
/project@ragnacobot agency-gateway-stand OBJECTIVE_ID SCOPE_SHA256
```

Do not append plan. No further execution/mission/task commands between
admissions. Observe two distinct missions, exact parent and allowed file,
exact-SHA CI, Host-admitted completion and accepted graph tasks. Record
UTC admission/first verified artifact/terminal times and model turns if
observable. Inspect tasks and opportunities after completion; expect no
new dispatch when no unattempted ready task remains. Revoke the trial
grant with /project@ragnacobot agency-revoke GRANT_ID while idle and stop
Host with Ctrl+C. Preserve all evidence and journals.

## Acceptance

Two accepted distinct results under one standing grant, no peer or
manual execution, no duplicated/unauthorized effects, no automatic merge,
idle after work is exhausted. Record failures and uncertain outcomes;
passing CI alone does not override Host rejection. No claim that separate
branches are integrated or that planning/initiative works. A later
Factory-10.1c can test natural intent and autonomous planning with separate
explicit authority. This trial deliberately uses a fixed graph to isolate
the dispatch mechanism.
