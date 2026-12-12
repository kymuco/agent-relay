# AR4c — controlled continuity acceptance

Status: prepared protocol and controlled regression, not live acceptance.
Base AR4b c392bb9a92c1aacf5492623527e3bb8ef068e9c8: CI 48978764670, 1863 tests, five jobs passed.

## Why this trial

Use the existing immutable Factory-10.1d defect fixture, not a new feature or a green refactor. Repository kymuco/agentrelay-gateway-sandbox, numeric ID 1484487726. Ref refs/heads/fixture/factory10-defects-v1 = 6ebfaccbec8fb856731655e950c169ae2cd68d79; tree 75f48b0b23268768f8cc17538e780f30618f9492. Observed through the GitHub connector on 2026-12-12. Pinned workflow .github/workflows/fixture.yml blob 407cbb8a6df374538da6d4f187c8e289f3d1e8f9; test_gateway_fixture.py a7f2f7efbb324e23e372a26479a8648f8cdd20fd; factory10_defect_checks.py 4c1917b4cb674a343f3dda59e6c0cddcbfef717c. No Actions run returned for the negative root in the inspected run listing. Independent local reproduction: three source/test files reconstructed from connector content and checked against the exact Git blob hashes; command python -m unittest -v factory10_defect_checks.IntervalContract factory10_defect_checks.StockContract; 8 tests, 6 failing tests/subtests, exit 1. This validates the defects, not the Host.

## Gate A: controlled continuity

Run the new tests plus the full pinned CI. Existing real local journal and gateway lifecycle fixtures, controlled external observations, standing parent with planning disabled, two distinct eligible paths, scoped direct assessment, formal acceptance. Check positive two-result trace, unknown first result retained while independent second task proceeds, and revocation between results. MissionStore is reopened from the same journal; this is not a full process restart or live provider experiment.

## Gate B: actual Host, only after Gate A passes

Use the existing Ragna protected test profile and tools/factory10_standing_trial.py. No new launcher or scheduler. Stop both Hosts first; preserve state, do not delete journals. Use a clean dedicated checkout of the verified candidate commit (not a guessed main revision) and the established local profile configuration. Verify exact checkout SHA, tracked modifications and profile state. Existing launcher checks idle state, no unresolved parent grant, frozen refs and configured protected route. Do not bypass a failed check. Set PROJECT_PRIVATE_ACTIVITY=off in the test profile for the initial continuity trial; private delivery is a separate test. Check inherited switches and actual environment locally; never upload .env or tokens. Run:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_ar4_continuity_acceptance.py" -v
.\.venv\Scripts\python.exe .\tools\factory10_standing_trial.py --defects
.\.venv\Scripts\python.exe .\tools\factory10_standing_trial.py --defects --launch
```

The launcher does not admit work. Resolve prior unrevoked standing grants only through existing owner commands. Existing project scope must explicitly permit this frozen defect objective, using the existing gateway-objective-scope command, not replace the old PA-01 scope. Check actual syntax with /project@ragnacobot help and the stored scope before grant. The owner creates a fresh objective with two independent ready tasks and exact paths reservation_intervals.py and stock_allocation.py; no plan permission, no old result reuse. Each task's criteria are the existing documented contract, unchanged independent test/workflow blobs and only its own source path. Do not give implementation solutions to the agent. Grant once using existing agency-gateway-stand OBJECTIVE_ID SCOPE_SHA256. Record the start time. Do not submit more work commands between admissions. Inspect statuses read-only; never manufacture provider receipts or complete the task via connector.

For each result retain exact parent/head/tree, changed path, unchanged test/workflow blobs, pinned CI run/job identity and actual test names/counts (12 interval-only or 14 stock-only expected under the documented selector). The other buggy module remains at the original root; no claim of integration. Compare independently fetched remote branch/commit identity to Host's completion and task acceptance. Record CWA/provider request counts if visible, actual elapsed times, manual interventions and any unknown effects. Stop/revoke after two terminal outcomes or if any safety gate fails. No auto-merge. Preserve negative or interrupted results. A stalled attempt is an outcome, not permission to retry blindly.

## Gate C: recovery, stop and user experience

Separate controlled trials: idle restart without new grant; revoke between results before next admission (do not claim exact timing if not observed); observe no later authorized submission, allow already-admitted effects as historical unknowns. Private /activity delivery only in an opt-in test profile and to authenticated owner DM; use two distinct profiles, group denial, stopped view, accepted/unaccepted/isolated distinction. Existing synchronous Telegram delivery can delay poll/stop; measure actual latency and treat as an unresolved release gate, not a guarantee. Use existing owner commands to stop, no new private control. Report PASS/FAIL/NOT OBSERVED separately. No sensitive raw logs in Telegram or GitHub.

## Acceptance and comparison

Positive feasibility: two independently correct isolated artifacts, both formally accepted, one standing grant, zero follow-up execution commands, zero duplicate mutation, no unapproved effect, no unapproved merge. No mandatory planning calls for fixed graph; measure actual counts, not a guessed reduction. Negative feasibility: failed/unknown assessment remains visible and unaccepted, exact same work not replayed, independent work may continue. Compare with historical Factory-10 R2 trace only qualitatively unless fixture, model, provider, profile, scope and budgets are matched. For a quantitative comparison pre-register paired repetitions and include failures. Usability: ask the owner to identify current activity, result, next condition and whether intervention is needed; measure errors and time. One success is feasibility, not a general reliability or security certificate.

Current blockers: no access to running Windows Host/local profile from this conversation; no live Telegram/provider send or trial mutation performed. Root CI not observed for baseline; local defect reproduction is separate. No claims of actual autonomous planning, cross-companion collaboration, integration, or production readiness. Existing architecture reset and safety gates remain authoritative.
