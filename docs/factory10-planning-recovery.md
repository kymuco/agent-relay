# Factory-10.1d-R2 — bounded planning failure recovery

## Observed incident

Trial B objective dfb15da5909143c3b3684123f4ecf846 and standing grant
f9feffad0111429aad4a2e11b2da2817. Plan c40591ac0af44c75a4494e5f8cf1bfb5
admitted 14:05:20; both pinned source files verified 14:05:53; generic
ValueError at 14:06:16. Status failed; no execution; discovery
continuous_plan_not_admitted; 3 plans and 6 missions remaining.
The actual exception cause was not preserved in plan status. Gateway
may have a committed raw response; do not infer the provider outcome.

Original signal was spent regardless of result. This was a deliberate
one-signal fence, not a budget outage. Preserve the debit and old failure.

## New behavior

Record a fixed diagnostic stage/code atomically with failed settlement.
No raw exception/response text, paths, credentials or provider body in
the new status/log fields. Distinguish source, transport/receipt,
response validation, identity, and graph settlement. Gateway decoder
and transport diagnostics change only for project planning.

For a scoped standing mixed grant, at most one **new**, separately
budgeted recovery planning proposal per original stable signal. It
requires the original failed response returned by the existing trusted
sender and rejected in the lane's parser with an allowlisted format
or task-field code. Reserve a different deterministic opportunity
digest; never remove or refund the original debit. Require the same
grant, exact unchanged claim context, original scope, valid receipt,
fresh returned response identity and live authority. The new claim
rechecks the predecessor and obtains verified source again. Its prompt
contains only the fixed previous error code and original constraints.
A normal applied/no_change recovery plan satisfies the original
planning signal and can support the existing adaptive continuation.
All validation, graph transaction, path, scope, identity, worker and
settlement fences remain in place. No automatic third attempt. The
retry limit is per signal, not per hour. A real owner direction or
terminal mission change may create a genuinely different signal.

No recovery from legacy failure without receipt/classification, wrong
request/source echo, scope/overlap/terminal-operation violations,
unknown or interrupted send, transport/decoder rejection, changed
context or invalidated grant. The Gateway decoder is NOT relaxed.
Recoverable syntax means an actual JSON parser syntax failure that
reaches the lane after a verified response, not every malformed
envelope. No repeat of a POST, interrupted claim, source mutation or
worker. A failed retry consumes budget and remains stopped. Capacity
waits use existing rolling profile budget; no new budget pool.
No automatic renewal, merging, peer delegation or credential changes.

Local journal is trusted. The returned response identity is recorded
for retry-eligible rejections; the production Gateway already verifies
and durably stores its transport receipt. Controlled tests use injected
responses. Unverified transport failures are deliberately not retried.
No retrospective recovery of a historical attempt or old grant.

## Operator protocol

Revoke old grant if still active; stop both Hosts. Preserve all journals.
Use new branch fix/factory10-1d-planning-recovery from PR64.

```powershell
git fetch origin fix/factory10-1d-planning-recovery
git switch --detach origin/fix/factory10-1d-planning-recovery
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_project_planning_recovery.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_gateway_cwa.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_project_adaptive_planning.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_project_gateway_objective_scope.py" -v
```

Optional safe read-only local reanalysis of the original failed attempt:
```powershell
.\.venv\Scripts\python.exe .\tools\factory10_planning_diagnose.py c40591ac0af44c75a4494e5f8cf1bfb5
```
It reconstructs the exact original prompt and verifies a unique
committed Gateway receipt; no raw output, backfill, send or grant.
If the original response was not durably observed or did pass the
current parser, the cause remains unknown. Reanalysis is not proof
of the original exception. The utility does not reconstruct recovery
prompt suffixes.

After green regressions, launch the same frozen defect fixture with
--defects --launch and use a fresh objective and explicit objective
scope. Do not reuse the old failed signal or manually force tasks.
Observe actual planning admissions, safe diagnostic codes, isolated
commits, CI and Host acceptances. If the first plan succeeds, no recovery
is needed. A recovered first plan adds one debit to the target of two
normal planning admissions; do not count it as a cost improvement.
