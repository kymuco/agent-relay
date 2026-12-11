# Factory-10.1d-R1 — Verification read recovery

## Incident (2026-12-11)

During the 10.1d live trial, two isolated changes were made but neither
mission was Host-accepted. Work #20 passed CI, then snapshot observation
reported tree_unavailable. Work #21 stopped at mission commit lineage.
Independent subsequent GitHub reads found both commits with the expected
base, one scoped file changed, and successful push workflows:

- #20: cf860c4ac565acfdefeb1f6e361947b0b346a28e, CI 48832704224.
- #21: 89731ffeaec9e8391a3dcb89b0036dd1a3f07bf0, CI 48833558540.

These are external historical observations, not restored local completion
receipts. The exact original cause is unknown: old readers collapsed HTTP,
transport, payload and identity failures into unavailable evidence. The
negative settlement correctly caused replanning. No 10.1d efficiency
acceptance can be inferred from the two failed settlements.

## R1 changes

Within the original live claim, re-read the identical immutable GitHub
commit or tree, or the exact branch ref. At most three REST GET attempts,
eight-second socket timeout per attempt, one/two-second backoff (honor
short explicit Retry-After up to five seconds). Retry only designated
transient HTTP failures and transport errors. Reject certificate failures,
malformed/oversized JSON, permanent HTTP failures, exhausted primary rate
limits, long Retry-After and mismatched or truncated evidence. The
existing exact identity and completeness validation is unchanged.
Protected post-write Git branch verification may retry one failed Git
read command; a successfully observed mismatching ref is not retried.
Generation/claim permission is checked before and after I/O and during
backoff. An in-flight I/O call is not forcibly cancelled. Timeout is not a
strict end-to-end wall-clock deadline. Fixed diagnostic codes, HTTP status,
attempt and recovery are logged; no credentials, response body or URL.

There is no retry of Developer, commit creation, CI triggering or mutation.
No change to acceptance requirements, scope, authority, mission budgets,
settlement transitions or historical records. After exhausted recovery
attempts the existing fail-closed behavior remains. R1 does not resume a
terminal mission, reconstruct missing pre-lineage checkpoints, recover
after Host restart, or handle an extended outage. Durable post-commit
verification continuation requires its own identity-bound recovery design
and tests; do not manually relabel these two historical missions as accepted.

## Validation

15 new controlled tests (14 read/adapter cases and one durable snapshot
case), no real network or source execution in the tests. Run from the
isolated branch after checking CI. Revoke the old standing grant
8784873cf767450b91ff474cdef8af9a using the old Host before stopping both
Hosts. Do not reset journals or mutate the fixture. A new live trial may
be admitted with a fresh objective and the same protected scope only
after the existing preflight passes. Actual transient recovery is
demonstrated by controlled fault injection; an ordinary successful run
alone does not establish that live transport recovery was exercised.

```powershell
git fetch origin fix/factory10-1d-verification-read-recovery
git switch --detach origin/fix/factory10-1d-verification-read-recovery
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_github_verification_read.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_mission_snapshot.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_project_adaptive_planning.py" -v
.\.venv\Scripts\python.exe .\tools\factory10_standing_trial.py
```

R1 live acceptance is separate from the 10.1d two-positive-settlement
planning comparison. Do not fabricate a network incident to force success.
