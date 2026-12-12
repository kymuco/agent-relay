# AR1 — Scoped cognition exchange: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** Remove the planning-specific receipt machinery and make the protected planning send/return boundary reusable, exactly bound to a live Host claim, and resistant to duplicate dispatch.

**Architecture:** Extend the existing Gateway CWA Intent/ACK/Receipt machinery, not the model output schema or the activity scheduler. AR1 migrates only the existing protected planning path; other purposes retain existing behavior until their individual migration. Reuse the existing SQLite journal, ControlState admission and PlanningLane live/settlement checks.

**Tech Stack:** Python 3.10–3.14, existing SQLite and unittest, no new dependencies.
**Spec:** docs/superpowers/specs/2026-12-12-agentrelay-architecture-reset-design.md
**Baseline:** 757476b932d60bddc56e13f66c142594ed85f8a4.

## Global constraints

No new authority, provider, budget, scheduler, destructive journal migration, fallback or auto-merge. No change to the protected route, existing semantic validation or isolated GitHub mutation policy. No live requests for unit tests. No replays of ambiguous dispatch. Existing committed evidence is immutable. Only fixed safe diagnostic codes may leave local diagnostics. Every protected operation is selected by Host-owned context, not a model field or an optional caller bypass.

## Review focus

- Actual BrowserlessHTTPClient dispatch callback timing: it must execute before provider dispatch, not merely before response delivery.
- Revocation/steering while blocked on transport lock or between reserve and ACK; no new dispatch admission after grant revocation. An already admitted request can be in flight; no claim of remote cancellation.
- Two concurrent callers for the same claim, different prompt for same attempt, intent-only and ACK-only crash.
- Foreign purpose/claim, corrupt receipt, valid stale receipt, cross-profile identity; no graph mutation or retry authorization.
- Historical R2/R3 decisions and protected/nonprotected route differences; no implicit downgrade, budget refund or altered owner state.

## Task 1 — characterize the boundary before changing production

Files: tests/test_gateway_cwa.py; actual installed or vendored chatgpt_web_adapter source; agent_control.py. Inspect the baseline before choosing exact adapter seam. Preserve the developer_turn mechanism (gateway_cwa.py:73 onward) as reference.

- [ ] Trace the actual adapter's on_dispatch_identity callback to the provider POST, including subprocess/RPC handoff. Record file and line and whether callback exception prevents dispatch. Test the actual pre-send seam with a fake HTTP transport that counts POST attempts; a mocked client.send entry is not evidence of network egress.
- [ ] Add regression cases using the real local journal and the existing ProtectedCwaTests hooks: owner grant revocation before ACK, while waiting for transport lock, after ACK and before returned result. Separately record send invocation, dispatch admission, provider POST and applied decision. For revoke-before-admission assert dispatch count == 0 and graph revision unchanged; after-admission assert graph revision unchanged and no follow-up effect, receipt may be historical.
- [ ] Add a two-caller same-claim reservation test using a barrier and two transport instances sharing the journal. Assert exactly one intent row for the deterministic attempt ID and at most one dispatch.
- [ ] Run python -m unittest discover -s tests -p "test_gateway_cwa.py" -v and the new targeted tests. Record failing cases and baseline results, not just CI color.
- [ ] Stop the protected migration if actual dispatch ordering is unverified or unsafe. Do not patch around a post-send hook with a success claim. This dependency is not yet verified in AR0.

## Task 2 — extend the existing transport with a scoped turn

Files: gateway_cwa.py, cognitive_response_contract.py (only if necessary), tests/test_gateway_cwa.py.
Produces: GatewayCwaTransport.scoped_turn(prompt, *, purpose, attempt_id, snapshot, generation, live) -> GatewayReply. Host provides attempt_id, exact bytes snapshot, original generation and callable returning bool. The first admitted purpose is gateway.project_planning. Public chat and existing developer_turn/decision remain unchanged.

- [ ] Tests: missing or malformed attempt ID, unsupported purpose, wrong generation, non-byte snapshot, noncallable guard -> no reservation and no client call; repeat same attempt ID after committed receipt or uncertain ACK -> no second dispatch.
- [ ] Implement scoped_turn by reusing _turn's existing attempt_id/snapshot/live parameters, not creating another receipt table. Validate purpose/identity/inputs and call _turn with original generation under the transport lock. At durable reservation and ACK, check live under the existing ControlState admission without recursively opening a write transaction while one is held. Verify the actual callback ordering from Task 1. Use SQLite primary-key uniqueness for one dispatch reservation, not a read-before-write duplicate check alone. On settlement recheck live before returning; historical receipts may be retained. Keep the lock order consistent with current developer_turn.
- [ ] Tests: duplicate, stale, timeout, stopped, foreign model/stream identity, unchanged old routes. Run test_gateway_cwa.py and existing developer gateway regressions. Verify RED then GREEN for new cases; commit this slice only once confirmed.

## Task 3 — shared read-only receipt resolver and protected planning migration

Files: project_bound_planning.py, project_planning.py, agent_relay.py, gateway_cognition.py; extract a small shared helper from project_bound_planning into gateway_cwa_receipts.py only for reusable receipt verification, not another journal.
Produces: verified_text(db, *, attempt_id, purpose, generation, snapshot, prompt, conversation_id) -> str. It retrieves the exact attempt row (not a scan that could match a different attempt), restores verified receipt, checks intent/ACK, prompt and snapshot bindings, all three identities and strict decoder. No network, transaction ownership remains with caller.

- [ ] Add failing tests in tests/test_project_bound_planning.py: wrong purpose/claim/attempt/snapshot/receipt/cid, missing ACK, changed response, duplicated concurrent caller, grant changed between transport lock and ACK, revoked returned response. All assert unchanged graph and no new child mission. Keep existing 12 R3 cases. For tests of same claim assert one attempt row and one dispatch.
- [ ] Derive the attempt ID in Host from a versioned namespace and immutable PlanningLane claim ID; use the existing canonical digest and convert to the identity shape required by bind_intent. Persist or deterministically derive protocol version from the durable claim, with a legacy explicit version for pre-migration claims. Never infer protocol version from model response; interrupted historical claims retain existing conservative behavior. Scope source receipt remains mandatory. Route _run_project_planning through scoped_turn with the exact permitted callback already defined for source observation. At finish derive required bound validation from trusted stored route/claim, not caller bound=False; preserve legacy explicit routes and tests. Only accept canonical semantic output mapped by the verified receipt; no raw fallback or authority expansion.
- [ ] Make the common receipt helper usable for later AR2 without migrating those purposes now. Keep purpose-specific parsing and decisions separate. Preserve R3 path-generated keys, independent tasks and source digest checks. Keep R2 recovery bounded and separately budgeted; any rejected receipt cannot authorize recovery.
- [ ] Run python -m unittest discover -s tests -p "test_project_bound_planning.py" -v, then test_project_planning_recovery.py, test_project_gateway_planning.py, test_project_gateway_objective_scope.py, test_project_adaptive_planning.py, test_gateway_cwa.py. Confirm source and scope tests and old journals remain valid. Commit once green.

## Task 4 — whole-path acceptance, not just lane tests

Files: existing Host route tests plus tests/test_project_bound_planning.py. Reuse real EventJournal, ControlState, AgencyStore and scoped Gateway; inject provider and GitHub boundary only.

- [ ] Exercise actual _run_project_planning with exact authorized fixture claim; no digest echo, no synthetic decision injection. Check accepted plan creates only admitted graph metadata, child mission only through existing opportunity/authority path. Model-provided scope expansion or extra technical fields reject.
- [ ] Run revocation/steering/expiry/restart and duplicate race tests at real Host call boundary. Historical verified response remains inspectable; no mutation or replay on stale result. Include parser malformed/negative response.
- [ ] Run python -m unittest discover -s tests -v; use existing GitHub Actions Windows/Python 3.11 and 3.14 matrix on exact commit. Report failing tests; no changes to CI to hide failures. Compare diff to spec and review every new safety gate. No independent subagent available here, so actual independent review is a release requirement, not a claimed result.
- [ ] Do not start a new live grant simply to demonstrate AR1. Record CI and regression results, outstanding transport assumptions and safe operator migration. AR2 is separate: goal evaluation receipt path and semantic-only schema; AR3 is separate: artifact/assessment continuity and review simplification. Do not use AR1 as proof of those features.

## Exit criterion

One protected planning path uses a Host-generated, claim-specific durable attempt and exact live checks at the real egress boundary; successful responses can be verified from immutable receipts, foreign/stale/duplicate inputs cannot apply; original safety and budget semantics remain. This is a deliberately narrow first slice, not a completed architecture reset. If the adapter cannot meet the dispatch contract, report it and block protected use rather than calling the new path safe.
