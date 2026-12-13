# NCD-03e.3 — integration evidence and shared capacity review

Review subject: 13643973e3a65242634915e1989639cfabbdc691. This is a manual source and CI review, not an independent security audit or live acceptance.

## Observations

- Workflow 49089871861, attempt 1, completed failure. Windows smoke, Linux 3.11 default, Linux 3.14 default, and Linux 3.14 selected succeeded. Linux 3.14 selected ran 2040 tests and reported OK. Linux 3.11 selected ran 2040 tests with one failure: test_live_loop_short_outage_long_outage_and_explicit_recovery, line 141, expected 3 model calls, observed 1. The same assertion failed in workflow 49089176092; an offset assertion in the same test failed on the earlier PR #102. Exact cause remains unresolved. A passing rerun is not a fix.
- The new Host integration tests establish simulated restart, exact child SHA, same Native chat, one-shot assessment, ambiguous transport and stop-before-dispatch behavior. They do not establish live provider correctness, stop during in-flight requests, full capacity bounds, or independent semantic certification.
- In agent_events.py, AssessmentWaits.arm counts only assessment_polls joined to waiting assessment_waits; native_successor_closures is not counted. reserve_successor likewise does not check shared pending capacity. An ordinary sequence of verified repairs and new activities can therefore exceed the intended four outstanding observations. This is a source-derived finding, not yet a reproduced failure.
- AgentRelay._tick_native_ci_wait and _tick_native_goal_assessment alternate root and child reservations using existing locks. Alternation limits starvation between lanes but is not a shared admission limit. Original context and snapshot checks are retained, and no additional repair grant is created.

## Test-first follow-up

Add two contract tests: a pending child counts toward the existing four-slot observation limit and releases the slot on terminal evidence; a repair is not reserved when all four observation slots are occupied. These tests are expected to fail on the review subject, but RED has not been observed yet. Add three guard regression tests for rate-limit and stale reservations, the eight-attempt budget across restarts, and not-configured CI. None of the new tests has been executed yet.

The fix must preserve a verified receipt even if capacity changes during an in-flight repair. Do not hold a scarce slot forever merely because an ambiguous provider effect has an unknown result. Check concurrency with the existing worker lock and SQLite transaction; avoid another scheduler, quota database, or additional write authority. No existing test, CI configuration or provider permissions are to be weakened.

## Release gate

Still open: capacity race tests, scope change and stop during I/O, privacy-safe user projection, transport recovery diagnosis, pinned full CI, exact stacked integration, isolated live acceptance and comparative utility evidence. Native tool instructions do not constitute a technical sandbox. No merge, deployment, or production acceptance follows from this review.

## RED evidence and candidate correction

Workflow 49090249205, Linux 3.11 default, job 151004872073, ran 2045 tests with exactly two failures: test_child_and_root_waits_share_capacity_and_release (line 461, arm unexpectedly returned True) and test_repair_not_reserved_while_all_four_observation_slots_occupied (line 473, reserve unexpectedly returned a claim). The three additional guard tests passed. Other configurations were still running when this job was inspected.

The correction counts root and child pending observations in the same SQLite transaction and defers repair reservation when all four isolated slots are occupied. No change to the existing tests or CI. It relies on the existing exclusive Host native worker lock: initial Native work holds it through _run_github_work and _arm_native_ci_wait, and _tick_native_successor holds it through finish_successor. The separate CI poller only settles/releases existing slots. A repair with unknown outcome is not counted indefinitely as a pending observation. This is a Host-level invariant, not a guarantee for arbitrary concurrent external callers of the journal methods; direct uncoordinated use is unsupported. No new grant or schema migration. Candidate validation pending. Transport recovery root cause remains open.
