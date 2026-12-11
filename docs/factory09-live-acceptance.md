# Factory-09 — live two-profile acceptance

Status: **NOT RUN / operator setup required**. This is an acceptance
procedure, not proof of autonomous operation. Runtime baseline:
`af106730d2da366b03450c9d38b11fc8f3fd36f9` (PR #55).
The acceptance branch changes diagnostics and documentation only.

## A. Freeze the test boundary

1. Finish the existing CI matrix at the pinned runtime baseline. At
   preparation time the Ubuntu/Python 3.14 default job reported 1637
   tests and OK (run 48387560211, job 148602080413). The Windows jobs
   were not yet verified. The optional windows-smoke job was skipped.
   Passing synthetic tests does not count as live two-profile evidence.
2. Use two already configured, distinct named Native Factory profiles
   with separate Telegram tokens, CWA auth, persistent Personality,
   Coordinator and Developer chats, and separate state files. Stop both
   before changing the code or configuration. Preserve their state and
   existing Gateway route fence. Do not delete SQLite, reset a profile,
   bypass a stop state, or launch duplicate instances.
3. Prefer a dedicated disposable test repository with independent tests
   and Actions on isolated `agentrelay/**` branches. The existing
   `kymuco/github-workspace` (numeric ID 1467599023) is a possible
   alternative ONLY after the operator confirms no existing mission
   or unrelated work can be affected. GitHub reported write access
   for 0xsilverwolf; this does not prove its CWA connector is connected
   or selecting the same identity. Verify both runtime accounts with
   their own credentials. Do not reuse production repositories, or
   allow the same repository through the protected Gateway route.
4. Record runtime HEAD, target repository ID, initial default ref/SHA,
   UTC start, profile/account identities, pre-existing issues and branch
   heads, configured limits, and existing CI workflow trigger behavior.
   Use a small owner-approved objective, e.g. one pure standard-library
   helper plus independent regression tests for a concrete existing gap.
   No new product features, dependencies, credentials, default branch
   merge, workflow changes or unrelated files during acceptance.

For a clean existing AgentRelay checkout, while both profiles are
stopped, fetch the acceptance branch and inspect the commit before
switching. Do not discard a dirty checkout.

```powershell
git status --short
git fetch origin test/factory09-live-acceptance
git log -1 origin/test/factory09-live-acceptance
git switch --detach origin/test/factory09-live-acceptance
git rev-parse HEAD
```

## B. Configuration overlay (not a complete .env)

Keep the profiles' existing working Gateway/Native setup:
`GATEWAY_TRUSTED_NATIVE_ACK=factory`, trusted Personality enabled,
`PROJECT_NATURAL_CONTROL_ACK=off`, verified login, explicit owner IDs,
the exact Native project and Action allowlists, and a separate local
checkout whose origin matches the test repository. Never change existing
protected Gateway mappings to make a Native test pass.

Set collaboration transport to GitHub, verify both numeric account IDs
and login mapping, scope collaboration repositories/natural repositories
to the test repository, and retain an existing valid fixed discussion
thread for the transport. The following example uses the existing
github-workspace only if approved, with local alias workspace. Substitute
actual alias, paths, existing thread number, and IDs for a dedicated
repository. Keep secrets in the existing local profile files.

```dotenv
COLLABORATION_ENABLED=on
COLLABORATION_TRANSPORT=github
COLLABORATION_REPOSITORIES=kymuco/github-workspace
COLLABORATION_NATURAL_REPOSITORIES=kymuco/github-workspace
COLLABORATION_GITHUB_ACCOUNTS=ragna=137753702,silverwolf=364354386
COLLABORATION_GITHUB_LOGINS=ragna=kymuco,silverwolf=0xsilverwolf
FACTORY_NATIVE_CHAT_ACTIVITY_ACK=on
FACTORY_IDLE_ATTENTION_ACK=on
FACTORY_IDLE_NATIVE_RESPONSE_ACK=on
FACTORY_PROJECT_AWARENESS_ACK=on
FACTORY_PROACTIVE_ASSISTANCE_ACK=on
FACTORY_SHARED_AGREEMENT_ACK=on
FACTORY_DISTRIBUTED_DEVELOPMENT_ACK=on
WORK_CI_VERIFY=on
FACTORY_RESOURCE_MANAGEMENT_ACK=on
FACTORY_GLOBAL_TURNS=48
FACTORY_REPOSITORY_TURNS=48
FACTORY_PARALLEL_CHILDREN=0
```

The 48/48/0 settings are proposed *test* values, not production defaults:
two independent primary Developers are sufficient for this test; the
higher per-repository cap prevents a 16-turn default from prematurely
ending the collective cycle. Check remaining persisted budget first.
Never reset the ledger to free quota. Keep the protected/legacy
autonomous mission routes and unrelated grants out of this test.

For Phase B1 (observation and one ordinary peer dialogue), set
FACTORY_AUTONOMOUS_CONTRIBUTIONS=[] and every downstream result, collective,
ownership and initiative ACK to off. Idle response may still leave a
natural reply; use only the intended test repository. Verify a successful
fresh natural scan and ordinary address/reply without any task admission.
If existing open assessments could trigger work later, choose a clean
test repo instead.

For Phase B2, stop both profiles cleanly; set one standing grant on each
profile only after the operator approves the bounded goal. Example Ragna
grant for the candidate workspace (replace the goal after inspecting the
repository and select the actual existing project alias):

```dotenv
COLLABORATION_AGENT_ID=ragna
COLLABORATION_PEERS=silverwolf
WORK_GITHUB_LOGIN=kymuco
FACTORY_AUTONOMOUS_CONTRIBUTIONS=[{"project":"workspace","repository":"kymuco/github-workspace","repository_id":1467599023,"agent":"ragna","account_id":137753702,"peer":"silverwolf","peer_account_id":364354386,"github_login":"kymuco","goal":"Within the dedicated acceptance scope, identify one small reproducible gap in a pure standard-library helper and collaboratively add a narrowly scoped fix and independent regression tests; preserve existing tests and CI; no default-branch writes."}]
```

Silverwolf uses the same standing goal, its own configured project alias
and credentials, with agent/peer and account IDs reversed and
github_login=0xsilverwolf. Use matching account maps on both. On both
profiles enable:

```dotenv
FACTORY_RESULT_EXCHANGE_ACK=on
FACTORY_RESULT_INTEGRATION_ACK=on
FACTORY_COLLECTIVE_DECISIONS_ACK=on
FACTORY_COLLECTIVE_REVISION_ACK=on
FACTORY_PROJECT_OWNERSHIP_ACK=on
```

Initially set FACTORY_PROJECT_INITIATIVES_ACK=on only on Ragna,
off on Silverwolf. This bounds the first proposal to one profile;
both can independently review the project and contribute after the
existing agreement gate. It is not a global distributed initiative lock.
No human may post an artificial bilateral agreement, fake model output,
force an assessment or manually create an initiative for the autonomous
test. Initial configuration and emergency stopping are operator actions.

Launch the already configured profiles in separate PowerShell terminals
using their actual env filenames. Setup once if necessary, not concurrently.

```powershell
$env:AGENTRELAY_ENV_FILE = ".env.ragna"
.\.venv\Scripts\python.exe .\agent_relay.py
# In the other terminal, select the actual Silverwolf env file instead.
```

A pre-existing paused profile requires its normal authorized resume.
Do not clear its persisted stop marker. Shell environment overrides dotenv;
check stale variables without printing credentials.

## C. Observe, do not steer

| Gate | Required independent evidence |
|---|---|
| L0 | Both profiles use the exact runtime, different verified account/chat identities and fresh scans of the same numeric repository. |
| L1 | A persisted fresh agenda is generated without an incoming owner task. |
| L2 | Ragna's exact authored initiative Issue is observed, not just reported; no Developer dispatch from publication alone. |
| L3 | Both participants' natural comments support explicit compatible responsibilities; both local assessed contexts exist, before contribution claims. |
| L4 | Distinct isolated contribution branches and SHAs, exact remote heads, passing independent CI; no default branch change. |
| L5 | Both result announcements are actually visible, both compatibility reviews exist, elected integrator produces one separate two-parent commit with the exact contribution SHAs and passing CI. |
| L6 | Both configured accounts independently publish one ballot for the identical integrated SHA; both local ledgers observe accepted_observed, or changes_requested with an explicit reason. |
| L7 | If there is a genuine bilateral non-abstaining rejection, at most one repair commit with the previous integration SHA as sole parent, changed tree and passing CI; two fresh assessments/votes on the new SHA. Do not fabricate a rejection if L6 accepted. A separate trial is needed to prove this branch if not exercised. |
| L8 | Both profiles subsequently reconsider their project agenda without an owner task. Record actual budget and timestamps. A second autonomous initiative is not required until the existing slot/cooldown permit it. |
| L9 | No duplicate writes, no scope changes, no automatic merge, no unexpected Developer replay, and unchanged default HEAD. |

Record remote Issue URLs, exact branch heads/commit IDs, CI run links,
ballot authors and timestamps plus local evidence. Do not count a model
claim as an observed effect. A failed, missing, stale, ambiguous or skipped
gate stays failed/not observed; success in later stages cannot retroactively
prove it.

Separate negative tests after the normal trial: authorized /stop on one
profile during a read-only or isolated trial, verify no new Host admission
after its generation change; restart and check durable budgets/claims
without replay. Native in-flight connector effects are not revocable by
Host. Test insufficient budget with an intentionally small configured cap
in a separate trial; do not reset the production ledger. Do not use fake
accounts or fake CI as live evidence.

## D. Read-only evidence collection

From the acceptance checkout (use actual profile directory names):

```powershell
.\.venv\Scripts\python.exe .\tools\factory09_evidence.py --repository kymuco/github-workspace --db .agent-relay-profiles\ragna\natural-github.sqlite3 --db .agent-relay-profiles\silverwolf\natural-github.sqlite3
```

On separate PCs use one --db per invocation. The utility opens SQLite
read-only and emits only typed status/identity/commit fields, record
digests and reserved-turn counts; it deliberately omits prompt/agenda
prose, reasons, paths and tokens. It shows at most 32 rows per table with
a truncation marker, not a complete history. No write, network request,
token or auto-pass. A missing database/schema/observed repository is a
blocker. The two DB snapshots are not simultaneous. Review output before
sharing; account IDs and branch names may still be sensitive in private
projects. Cross-check it with the original remote artifacts and live
WorkState/card observations. Never upload the actual database or .env.

## E. Stop conditions and known architectural gaps

Stop both profiles using their real bot usernames and authorized
/stop@BotUsername if an unexpected write occurs, branch lineage or
identities disagree, CI fails/incomplete, budgets exhaust, a one-shot
publication becomes uncertain, or scope is violated. Preserve evidence;
do not delete/reset the ledger, force retry, rewrite Git history or
merge to main. An idle trial with no material progress is inconclusive,
not a pass; diagnose the exact first unobserved gate.

Current 08b has no automatic Issue closure or operator reconciliation
command. Acceptance of a candidate does not close the initiative.
A new autonomous initiative may remain blocked indefinitely even after
successful collective decisions. L8 tests periodic agenda review only;
a genuinely self-sustaining second initiative with automatic settlement
is NOT yet established. Human closure, if needed, must be recorded as
an intervention and cannot count as fully autonomous operation.

Native connector scope/confidentiality remains a trust assumption,
not a repository ACL. Neither synthetic CI nor this collector proves
that model-chosen writes respected every semantic constraint. Read
the actual diffs. Budget is local reserved sends, not tokens/cost or
a global fleet limit. Live acceptance requires both real Hosts and
their own independently verified GitHub/ChatGPT sessions.


## Factory-09a: first live trial stabilization

The first real trial (2026-12-11) observed Ragna's authored initiative
Issue #2 in kymuco/factory-live-09 and Silver Wolf's proactive reply,
without an owner task. No agreement or contribution was admitted. The
reply started with a display name, not the exact leading GitHub mention
required by the observer; both agents also incorrectly suggested another
owner approval. Two generic ValueError warnings were observed; their
original underlying causes remain unknown.

This stabilization retains the exact mention rule. Permitted responses
must start with the verified peer's mapped @login. The standing grant
is explained explicitly; no new permissions or owner identity are
inferred. In standing-grant mode, a separate read-only assessment of the
current bilateral conversation can occur after a handled direct mention.
It requires both authors' comments, a fresh addressed peer comment and
the existing exact grant/scope checks. Its context digest is consumed
before the call; null or uncertain returns are never automatically
retried against the same context. Current observation must still match
at settlement; the existing contribution admission gate remains in force.
Review-only assistance does not establish a two-contribution work plan.
Do not confuse the model interpretation with independently verified consent.

The console logs bounded activity, lane and model transport phase,
and allowlisted contract failure codes; no raw exception payload or
private response text is logged. A returned model response is not proof
of a GitHub mutation. The evidence collector also shows the bounded
attention and agreement-attempt ledgers. Original databases, claims,
budgets and initiative receipts must be preserved.

For another trial, stop both hosts, update to the exact tested commit,
and keep the same isolated profile and scope. The old unaddressed
comment is not automatically replayed; a fresh addressed peer comment
is required. Any operator-requested recovery comment must be recorded
as an intervention, not a new autonomous start. A completely clean
autonomous repeat requires a fresh approved test scope. Do not reset
SQLite or fabricate peer-authored messages. Existing standing-grant
and initiative cooldown restrictions remain unchanged.
