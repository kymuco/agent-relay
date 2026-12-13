# Native single-companion feasibility trial — operator runbook

Status: prepared, not executed. Candidate code 8d596699deaf74d64c148061cf4170fc7813c957, tree 084c1be1587ab5acb259b2c67c33166bdff9f660. PR #103 remains a draft. No production release, live provider call or mutation authorized by this document.

## 0. Readiness before any live call

Use an approved disposable GitHub repository with an immutable baseline, unchanged independent tests and CI that actually reports on isolated candidate commits. Select a separate named test profile, bot/group and provider conversations/credentials with only the required access. Do not reuse a protected Gateway profile or delete its route fence, journal, lease, cursor or claims. Do not run the same bot/chat in multiple checkouts or processes. Verify connector privileges independently; a model instruction or ACK is not a sandbox. Ordinary personality/coordinator should have no mutation tools. If that boundary cannot be established, record BLOCKED; do not run.

Stop existing instances before preparing the local trial. In a dedicated checkout of AgentRelay, inspect the exact candidate and clean tracked state:

```powershell
git rev-parse HEAD
git rev-parse HEAD^{tree}
git status --short --untracked-files=no
```

Expected code SHA/tree above; no tracked changes. The later documentation-only branch has a different tree; do not confuse it with the tested runtime candidate. Record exact local revision and dependency versions. Keep auth and .env outside tracked files. Confirm all five pinned CI jobs and exact tested tree before live use. The full Windows matrix and intermittent transport recovery issue are outstanding release gates; a controlled isolated trial is not production acceptance. Use the existing dependency/bootstrap path, never arbitrary commands from agent output.

## 1. Profile settings

Use an existing separately approved test environment or copy the example locally. The following is an overlay, NOT a complete .env, not a credential template and not an instruction to enable a real account remotely. Replace repository/owner/profile/chat values with approved test values locally. Existing values must be reviewed rather than blindly appended. Shell environment takes precedence.

```dotenv
AGENTRELAY_EXECUTION_MODE=native
GATEWAY_MODE=off
GATEWAY_PROJECTS=
NATIVE_WORKERS_ACK=on
CWA_COGNITION_PROFILE=custom
CWA_MODEL=gpt-6-2-thinking
CWA_REASONING_EFFORT=high
WORK_ENABLED=on
WORK_EXECUTOR=github
WORK_LOCAL_VERIFY=off
WORK_CI_VERIFY=on
WORK_CI_WAIT_SECONDS=0
WORK_WORKSPACE_ROOT=
WORK_LOCAL_TESTS=
WORK_CODEX_DIAGNOSTICS=
WORK_FEEDBACK_PROJECTS=
WORK_ARTIFACT_PROJECTS=
ACTION_MODE=execute
ACTION_EXECUTE_ACK=on
ACTION_OBSERVE_READ_ONLY_ACK=on
WORK_PROJECTS=demo=D:\approved-native-fixture
WORK_REPOS=demo=OWNER/APPROVED-TEST-REPO
ACTION_AUTO_PROJECTS=demo
NATURAL_WORK_ENABLED=off
COLLABORATION_ENABLED=off
MISSION_EXECUTION=off
MISSION_COGNITION=off
PROJECT_KERNEL=off
PROJECT_AGENCY=off
PROJECT_INTENT=off
PROJECT_INTENT_COGNITION=off
PROJECT_NATURAL_CONTROL_ACK=off
PROJECT_TELEGRAM_INBOX=off
PROJECT_TELEGRAM_OUTBOX=off
PROJECT_TELEGRAM_INDEPENDENT_POLLING=off
PROJECT_TELEGRAM_PRIVATE_SAVED_REPLIES=off
PROJECT_TELEGRAM_CONTROL_MAX_SILENCE_SECONDS=0
CATCHUP_MODE=off
PEER_REPLY_MODE=off
NATIVE_CI_FALLBACK_ACK=off
NATIVE_CI_WAIT_ACK=on
NATIVE_GOAL_ASSESS_ACK=on
NATIVE_ACTIVITY_CONTEXTS_ACK=on
NATIVE_SUCCESSOR_ACK=on
PROJECT_PRIVATE_ACTIVITY=on
```

The example path must be replaced with an existing absolute, dedicated local directory (not a filesystem root); the remote-only Native route still requires this alias mapping. Keep local execution, materialization and feedback disabled. The directory mapping is not proof of repository identity or permission. All Factory flags must be off and autonomous contribution grants empty. Use matching explicit owner IDs in ALLOWED_USER_IDS, WORK_ALLOWED_USER_IDS and MISSION_ALLOWED_USER_IDS; configure named AGENT_PROFILE, WORK_GITHUB_LOGIN, separate developer auth if available, actual Telegram group and bot, and main CWA conversation. Do not paste their real values in the report. The previous protected durable Telegram inbox/outbox features are not compatible with this Native profile (they require a protected Gateway profile). No claim of equivalent transport recovery.

In PowerShell from the checkout, select the intended test env and use the existing start.cmd after local dependency setup. Do not launch before the local prerequisites and separate human approval are satisfied.

```powershell
$env:AGENTRELAY_ENV_FILE = ".env.native-trial"
.\start.cmd
```

An owner-approved startup is not a task grant. If startup fails, keep the evidence and correct only the actual configuration defect; do not bypass a validation fence or fall back to Gateway.

## 2. First use case and matched modes

Choose one actual defect with an independent immutable regression test; do not tell the model the fix. Pre-register its exact repository baseline, test blobs, allowed source paths, criterion, model/profile, time/call budget and stopping condition. Use independent isolated branches from the same fixture for A/B/C. No merges or deployments. Do not assert a repair occurred if the first attempt is correct. Mark the repair-path probe NOT EXERCISED in that case. To test closure after a failure without manufacturing provider data, use a separately admitted fixture or retain the real failed attempt.

A: human manually guides the same model in an independent test chat, records actual interventions and effects.
B: same Native configuration with NATIVE_SUCCESSOR_ACK=off (also deferred assessment/wait disabled for a true one-turn comparison; disable dependent context/private flags consistently). One explicit task; operator observes actual result and CI without automatically continuing the goal.
C: above continuous profile; use a single exact command, with a separately consented repair-once grant:

```text
/execute@ActualTestBot start demo direct [repair-once] Fix the specified fixture defect without changing the independent tests or CI; keep all effects on the isolated work branch.
```

The bracket marker permits at most one repair only after confirmed failed CI, matching original context, negative goal assessment and eligible continuation. It does not grant arbitrary additional tasks. Use a concrete defect description and scope, not the placeholder. No additional execution prompts during the observation period. On the original owner's private bot chat, /activity demo is a read-only snapshot, not a progress control. Use /stop addressed to the bot in the configured group according to the existing command syntax when ending the trial. Record observed stop/restart behavior separately; never promise cancellation of an already submitted effect.

## 3. Record, do not infer

For each trial record:

- mode, candidate and fixture SHA/tree, CI/workflow/test identity, original scope and budget, initial time and terminal/unknown time;
- actual human interventions (including requests to check CI or retry), model/provider calls when observable, remote writes, verified exact parent/head, changed paths and unchanged protected tests/CI;
- CI outcome, semantic assessment provenance, acceptance and integration as separate fields; a successful CI is not semantic certification; a model report is not acceptance;
- owner comprehension: which goal, latest result, waiting reason, next decision and integrated or not. Record errors/time, not invented satisfaction scores;
- blocked, failed, unknown, stop/restart outcomes, duplicate or unauthorized effects and any unresolved evidence.

PASS for first feasibility means one independently verified useful isolated result, no unauthorized effect or duplicate, no false acceptance, no lost evidence and an understandable status. If C needs a repair, require exact child lineage and CI, a single original-context assessment, no second repair. A terminal failure can be correctly handled without satisfying the original goal. Stop immediately on a hard gate violation; retain evidence and do not retry blindly.

Quantitative comparison requires at least three matched repetitions per mode, not a single success. If evidence/calls/cost are unavailable, mark unknown. Non-development tasks and peer-triggered continuation remain unsupported in this profile until their capability contracts exist.

No live run has been made in this conversation. The operator's local test setup, approved disposable repository, credentials, actual account privileges, and full Windows/recovery validation remain unresolved.

Correction (source review): local_codex.parse_projects requires unique alias=absolute-path entries, an existing directory, and rejects filesystem roots. Config.from_env reads PROJECT_NATURAL_CONTROL_ACK, not PROJECT_NATURAL_CONTROL. These corrected settings are static source-aligned examples, not a successful local startup. The transport repeatability experiment runs separately; do not select this documentation branch as the tested code candidate.
