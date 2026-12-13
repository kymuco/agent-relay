# Native Autonomous Judgment — AJ-01 implementation plan

**Goal:** Separate semantic goal satisfaction from the model's decision to continue, wait, ask or stop without changing current live Native Chat behavior.

**Architecture:** Add a versioned advisory contract alongside the existing native_goal_assessment contract. No scheduler, grant, transport or storage modification. Verify its observable semantics first, then separately design the durable admission boundary. The first slice is a testable contract experiment, not autonomy in production.

**Tech stack:** Python standard library, existing strict JSON parser, unittest, pinned CI. Spec: docs/superpowers/specs/2026-12-13-native-autonomous-judgment-design.md.

## Constraints and review focus

Preserve every legacy test and signature, no automatic upgrade of historic grants. Reject duplicate/unknown fields, invalid Unicode, type confusion, unknown evidence aliases, fabricated authority, unsupported achievement and semantic/resource conflation. Use actual existing parser semantics (inspect github_work.strict_object before coding). Do not change production scheduling to satisfy a parser test. No remote model calls, no credential access, no merge. For actual execution, future grant admission is required; tests are offline. No model-authored host identity fields.

## Task 1 — versioned semantic contract

Files: native_goal_assessment.py (new distinct v2 functions judgment_prompt_for(evidence_catalog, original_request), parse_judgment(text, evidence_catalog); exact final signature can be revised before implementation if existing parser behavior requires it); tests/test_native_autonomous_judgment.py (new offline unit tests). Evidence catalog is a Host-provided mapping of opaque allowed string aliases to bounded fact descriptions; validate aliases, fact descriptions, count and total length before prompt construction. Proposed limits: at most 32 aliases, 1-64 ASCII letters/digits/._- starting alphanumeric; each fact <=1000 chars, request <=16000 chars, total rendered prompt <=96000 UTF-8 bytes, reason <=1000 chars, description <=2000, success_condition <=1000. Explicitly record these as wire/size constraints, not limits on reasoning turns. Reject empty or malformed catalog values, do not silently drop.

- [ ] Inspect strict_object and existing report validation; pin baseline source, test inventory and exact CI evidence.
- [ ] Write failing tests for all four dispositions; stop achieved vs blocked/no further value; continue after passed or unavailable CI; wait with specific condition; ask specific necessary decision; no CI gating; no synthetic iteration field; stop not satisfied must be allowed; evidence refs known and unique, achieved requires nonempty refs; reject extra authority fields, stale/unknown aliases, malformed JSON, duplicate keys, bool/wrong types, invalid/control/surrogate characters and over-limit strings. Test absence of runtime authority/dispatch. Test prompt does not require fixed steps, failed CI or fixed feedback count; prompt treats facts/original request as context not permission.
- [ ] Publish isolated RED (tests only) and verify expected failure, no unrelated failure. No weakening existing tests.
- [ ] Implement minimal v2 parse and prompt using existing bounded-text/strict parsing where compatible; use exact schema and cross-field rules in spec. Return validated copy or explicit invalid result consistent with existing parse convention. Do not alter v1 prompt or grant.
- [ ] Run focused tests and full pinned CI; confirm all v1 tests including one-repair and no replay still pass. Local checkout availability must be established, otherwise use pinned CI and report gap.
- [ ] Review actual changed files, parser behavior and negative cases. Document what contract cannot prove. Do not set a new live config flag or wire to Host until AJ-02 admission design and technical tool boundary are reviewed.

## Exit criterion

AJ-01 establishes only that a model can express a useful semantic decision, including stopping with incomplete goal and continuing with green CI, without creating permission. It does not demonstrate an autonomous loop. Next task requires mapping existing durable event/receipt identity, proving scope and revocation across events, and deciding how capability enforcement is provided. Do not make a new scheduler or add a speculative second ledger. Preserve existing #103 integration candidate and keep all experiment branches excluded.
