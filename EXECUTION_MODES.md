# Execution modes: native-first, managed when needed

Status: proposed product and architecture decision (documentation only).
This describes the intended product, not a claim that every route is implemented.
Baseline: 5081045076702500758b6490cf3f3216fa40110b.

## Product rule

AgentRelay is infrastructure for continuous activity, not a replacement for
the intelligence or tools of the connected environment. Give an intelligent
worker an intention, relevant context and an authorized scope; let it decide
how to work. Do not require a separate Host/model exchange for every file,
search or reasoning step when the selected environment can perform those
actions itself. Prefer useful, professional, timely results over orchestrator
complexity.

## Two first-class modes

**Native Chat** delegates a meaningful unit of work to a capable chat with
its own tools, connectors, research, analysis and coding environment. Let the
chat investigate, choose a strategy, execute authorized actions and return
results with evidence and limitations. A final structured receipt may bind
the result to an activity; it is not a per-tool instruction protocol.
Users with only a supported chat transport must be able to use AgentRelay
without a separate model API subscription or mandatory managed proposal lane.

**Managed Gateway** supplies tools and controls to models that lack a suitable
native environment, including API and local models, or to tasks explicitly
requiring technically enforced operation limits. Reuse the existing
Capability Gateway, scope checks and journals. This mode must be usable
without an external agentic chat, given a supported model adapter and required
tool credentials. Avoid redundant orchestration where an API already offers
suitable capabilities.

Chat versus API is a common configuration distinction, not a universal
capability or trust classification. Availability must be established for
the actual environment, identity, configured tools and task.

## User choice, not mandatory routing

Target user-facing preference: Native Chat, Managed Gateway, or Auto.
Native-only and Managed-only are complete supported configurations to achieve,
not temporary degradations or promises about the current release. A chat-first
operator may explicitly choose Native Chat and keep it as the preferred route.
No automatic conversion to Managed merely because it exists. Auto is optional
for operators who enable it; choose once per meaningful work unit using actual
capabilities, permissions and task needs, not model branding or each tool call.
Avoid introducing an additional router model or a third runtime unless
measured need justifies it. If no eligible route exists, explain the missing
capability. A route switch cannot widen authority, bypass a protected scope,
or repeat a possibly executed effect; reconcile ambiguous results first.
Never silently switch an explicitly selected mode.

## NCD-01a: explicit Native Chat startup (candidate)

Set `AGENTRELAY_EXECUTION_MODE=native` in a dedicated, authorized profile.
The existing native CWA/GitHub path is selected with `GATEWAY_MODE=off` (or
unset) and empty `GATEWAY_PROJECTS`. The flag never overrides incompatible
Gateway configuration or enables work automatically. If GitHub work is
configured, `WORK_EXECUTOR=github` remains the existing native worker route.
All existing owner, account, startup and sticky route-fence checks still
apply. Do not reuse or reset a protected profile to bypass these checks.
No model API key or managed mutation token is needed by this route; existing
chat authentication and any independently configured verification credentials
remain necessary. Omitting the flag preserves legacy startup behavior.
`managed` and `auto` are not yet selectable by this new flag; existing
Gateway configuration remains unchanged. Native Factory and AR4c continuity
are not enabled by this selection. Live tool and account verification is
still required on a separate authorized test repository.

## NCD-01d: standalone explicit Native worker Host (candidate)

Use a separate authorized named profile, repository and chat identity, without
a protected Gateway history. Keep the original protected profile unchanged.
In addition to the existing GitHub Native Agency configuration, set:

```ini
AGENTRELAY_EXECUTION_MODE=native
GATEWAY_MODE=off
NATIVE_WORKERS_ACK=on
```

Use the existing explicit owner command:
`/execute@BOT start PROJECT direct TASK`. The Host admits the request once,
then the existing native Developer handles the work using its own tools.
The Host uses existing commit/CI observation and result handling. No
managed mutation adapter or additional model router is constructed.
No new account or repository permission is implied by this switch.

This first slice requires a named GitHub work profile, explicit execute
acknowledgements, authorized project aliases and owner IDs, verified account
selection, GPT-6.2 Thinking with the existing high/extended contract and CI
verification. Disable mission cognition/execution, Project Kernel, legacy
natural work, autonomous Factory and collaboration settings, and local
execution/feedback. Existing authentication, repository mapping and CI
observation setup are still required. Startup fails on protected history
rather than migrating it. Coordinated, natural-language Factory admission
and standing activity are not enabled by this slice.

The native worker pool reuses the already constructed coordinator/developer
clients and durable conversation registry. Provider tools retain their actual
permissions; this route is not a connector sandbox. Do not turn off the
Gateway in a protected profile to use it. A new live test is required to
establish actual developer connector availability and result acceptance.

## NCD-01i: optional native CI report (candidate)

For an already admitted standalone direct Native task, the optional
`NATIVE_CI_FALLBACK_ACK=on` setting permits one additional read-only
observation through the same Developer chat when the Host observes explicit
GitHub API rate-limit exhaustion. It does not acquire credentials or remove
`WORK_CI_TOKEN` from any profile. Successful Host CI and pending runs do not
trigger this fallback. Other routes and protected profiles remain unchanged.

The report is tied to the original repository, isolated branch and exact
commit. The existing authenticated chat transport, account instruction and
JSON envelope parser are reused. Native connector permissions are not
technically limited by the read-only prompt. The returned result is stored as
`native_ci_report` (Developer-reported only), never as independent Host CI.
It cannot trigger repairs, semantic completion or new authority. The active
task is not replayed on restart. No historical dispatch or durable scheduling
is added here; recovery of a pending independent observation remains separate.

## NCD-03b: bounded Host observation after development (candidate)

For a standalone Native direct profile, set `NATIVE_CI_WAIT_ACK=on`
to retain an automatic observation for a just-finalized owner task whose
admitted cloud verification is pending, unavailable or not yet run.
The initial Host observation uses zero polling wait in this mode.
The original work result remains needs_review; the separate observation
is waiting, then ready when a matching terminal CI snapshot is recorded.
The existing Developer lock is released when the original work exits.

The existing serial Host scheduler reserves a read-only observation in
the local event journal before starting a managed thread. No extra
scheduler or chat call is needed. One automatic waiting result per
profile and control generation is supported; additional results remain
reviewable without automatic scheduling. Up to eight deferred reads per
wait, spaced at least 60 seconds apart; unavailable responses back off,
explicit rate limits honor reset hints or defer an hour if unknown.
Restart preserves the budget and next observation time. A crash can
consume a read attempt without a result. No development replay.

The original owner, group, configured project, isolated branch and SHA
are retained and rechecked with current profile scope and generation.
Global /stop fences observation; /resume does not reauthorize waits
from a prior generation. /work stop remains task-execution control,
not cancellation of a historical observation. Existing Host CI tokens
are preserved. Other profiles remain unchanged; this option is off by
default. An arm failure leaves the original result intact; old work is
never automatically registered from historical events. No semantic goal
completion or conversation resumption is implied by ready CI evidence.
The first implementation does not auto-notify Telegram on observation
completion; it logs the outcome and retains the durable ready record.

## NCD-03c: return to the original goal for assessment (candidate)

For an explicitly admitted standalone Native direct task, additionally
set `NATIVE_GOAL_ASSESS_ACK=on` with `NATIVE_CI_WAIT_ACK=on`. This
opt-in is off by default. Only newly armed waits are eligible; existing
historical waits are not upgraded. If no human amendments were applied
or left pending, save the original owner request and digest, original
dispatch claim identifiers, exact retained work snapshot digest, selected
account name and Developer conversation identity alongside the wait.
These are local profile data and include the full original request.

When the reserved Host observation records terminal CI, the existing
scheduler may reserve one semantic assessment of the result. It checks
the current owner, project, group, control generation, original action
claim, unchanged work snapshot and conversation identity. It must
acquire the existing Native worker lock. If a later task has replaced
the original work context, leave the observation ready for review and
do not automatically send it to the reused Developer chat. This is not
multi-activity conversation isolation or verification of external edits
to the provider conversation.

The same authenticated Developer conversation receives the original
request as historical context and the observed CI, not a new owner
command. It is instructed to assess the result without tools or further
work. The existing verified CWA response transport and JSON parser are
reused. This instruction is not a technical sandbox for provider tools.
The result is a separate Developer-reported judgment (satisfied,
not_satisfied or uncertain), not semantic certification, independent
verification, renewed write authority or a change to the historical
task status. A reservation is consumed before dispatch. Ambiguous
transport, crash, invalid report or revoked generation never causes
an automatic retry. The local assessment projection records returned
or unknown; the fixed outcome is logged. No automatic repair, Telegram
delivery of private assessment text, or new activity dispatch is added.

## NCD-03d: isolated Native activity conversations (candidate)

With `NATIVE_ACTIVITY_CONTEXTS_ACK=on`, in addition to
`NATIVE_CI_WAIT_ACK=on` and `NATIVE_GOAL_ASSESS_ACK=on`, newly admitted
standalone direct tasks use an activity-specific Developer conversation.
Its immutable lane name is derived from the Host-issued isolated branch
UUID, not a reusable worker slot or user-provided conversation ID.
The existing ChatRegistry and ProfileOwnership enforce unique conversation
ownership across lanes and named profiles. The same authenticated client
and verified response transport are reused, with one model turn at a
time under the existing Native worker lock. No new account, bot or
model service is required.

At most four outstanding automatic CI waits with remaining poll budget
may be armed in this mode, instead of one. Poll requests remain serialized
and each wait retains its existing eight-attempt budget. When terminal
evidence arrives, the scheduler can assess a retained earlier activity
even after newer work, but only using its own saved conversation, original
action claim, exact immutable result snapshot, active generation and
current owner/project/group scope. The legacy shared Developer route
retains the latest-work constraint. Enabling the mode does not upgrade
older shared-chat waits or create a new authority grant. Disabling it
does not silently route activity assessment into the shared conversation.

This is logical separation of conversations and outstanding activity,
not concurrent model execution, isolation of provider-level memory or
connector permissions. Provider conversation edits outside Host remain
unverified. Uncertain dispatch is not replayed. Retained work history
limits assessment eligibility; evicted work stays historical and cannot
wake a model. Conversation ownership is never recycled or automatically
deleted by this slice. No automatic repair, cross-agent event delivery,
shared memory implementation, new scheduler or user-facing activity list.

## NCD-03e: semantic successor proposal (candidate)

In the opt-in isolated activity context mode, the existing goal-assessment
turn also proposes one semantic next step. No additional model turn or
configuration flag is required. The original owner request and verified
historical CI observation remain the context. The response contains
`next_step` with a disposition (finish, continue, wait or ask_owner),
a bounded natural-language description and success condition. A satisfied
goal must recommend finish with empty description and success condition;
other assessments must not recommend successful completion. The legacy
shared Developer assessment contract is unchanged.

The proposal is Developer-reported data, not an executable command, a
permission grant, independently certified completion, or a subscription to
an external event. It is saved with the existing one-shot assessment and
cannot cause automatic dispatch or modification of work history. Invalid
or contradictory proposals are rejected without automatic retry. The
model is instructed not to call tools; this is not a provider sandbox.

A local operator can read the saved projection using the existing
`work_ci_reobservation.py` command with `--goal-result` in place of
`--output` or `--receipt`, specifying the exact profile, work ID, repository
and commit. This mode binds the historical event in a read-only SQLite
transaction and returns the existing assessment projection, without model
calls, network requests or journal writes. Free text in the report is
untrusted and may contain sensitive material; no automatic Telegram
publication is added. Actual successor admission and execution require
a separate bounded lifecycle with current authority and effect checks.

## NCD-03e.2: one preauthorized repair after deferred CI (candidate)

Opt in with `NATIVE_SUCCESSOR_ACK=on` in an already enabled standalone
isolated activity context profile. For a newly admitted direct task the
owner may explicitly prepend `[repair-once] ` to the task in the targeted
`/execute@BOT start PROJECT direct ...` command. This grants at most one
additional repair turn after a deferred Host CI failure, within the original
source-change intent. It is not a general continuous-work grant. The flag
alone does not authorize a repair; previous waits are not upgraded.

An unchanged retained snapshot, original owner claim, current generation,
account, project, group, isolated branch and dedicated conversation must
still match. The admitted original plan must be cloud-only, with no retained
artifacts. A returned assessment must say not_satisfied and propose continue,
and the reserved Host observation must have failed. Reserve the one-shot
repair durably before network acquisition. Reobserve the original CI and
verify the exact current branch head before sending. If unavailable or no
longer failing, stop without dispatch. A consumed reservation cannot be
replayed, even on crash or ambiguous transport.

Use the original authenticated Developer conversation and existing repair
prompt/parser. The proposal is data, not new authority; the original task is
the scope ceiling. Instruct the model to make at most one source commit,
preserve tests and CI, and return unchanged or blocked if inappropriate.
Verify the returned branch head, sole parent and changed tree independently.
Keep cloud verification and observe the new SHA once. Record the outcome
separately from the historical work snapshot; a verified commit is not
proof of semantic completion or an independently proven path-level scope.
No automatic second repair, waiting on the successor, new branch, merge,
rollback, historical status rewrite, or new scheduler. The Host does not
technically sandbox the native GitHub connector; prompt constraints on
changed files and other effects are not enforced ACLs.

The existing local `--goal-result` projection includes the successor
reservation/result, if any. A pending or unavailable successor CI remains
unresolved, and an unknown outcome requires reconciliation, not replay.

## Shared activity lifecycle

Both modes should share existing activity identity, goal/context, admission,
result observation, settlement, cancellation and continuation semantics.
Keep route-specific tool mechanics behind the activity boundary. Preserve
history and distinguish worker reports from independently observed facts.
The user should see the outcome, unresolved issues and whether intervention
is required; technical routing and verification details are secondary.

## Authority without micromanagement

Native Chat relies on the actual permissions of the connected account and
tools, the user's explicit delegation, and the provider's approval controls.
A prompt is not a technical sandbox. Trust professional judgment without
claiming it eliminates mistakes, prompt injection or unexpected effects.
Use least-privilege accounts and repository isolation where available.
Do not expose a protected repository through an unrestricted native route.
Require additional authority for effects outside the original scope or for
actions requiring approval under existing policy. Do not require repeated
owner confirmations for routine actions already authorized.

Managed Gateway remains available for enforceable narrow operation scope.
Retain protected-route fences; never fall back around them. Host stop/revoke
prevents further admitted work; cancellation of an already submitted native
operation is not guaranteed. Record ambiguous effects and reconcile rather
than replaying. No automatic merge or expansion of repository scope in the
planned comparison experiment.

Independent verification should be proportionate to consequence and user
criteria. A native worker may inspect CI and report evidence itself. A Host
or other independent observer may verify exact commit/run identities and
required evidence when acceptance depends on it. AR4e should enhance this
boundary, not recreate the developer's native tools or require a second
model to rubber-stamp every action. Missing evidence remains unknown; CI
success alone is not proof of semantic correctness or a specific test.

## Existing implementation and gaps

- github_work.py developer_prompt enables native connector work with a
  structured final report; the report is not itself independent verification.
- gateway_trusted_workers.py supports native work and Factory activity, but
  its routing is explicitly not connector sandboxing.
- mission_gateway_loop.py uses bounded proposal-only JSON actions and forbids
  native tools; this is suitable for the managed route, not the universal
  definition of intelligence.
- gateway_runtime.py prohibits overlap between managed and native repository
  configurations. gateway_isolation.py disables opaque clients in protected
  profiles. agent_relay.py currently admits the tested Agency Gateway lane
  through the protected proposal route. Do not remove these checks to
  simulate native-only support.
- The managed AR4c LIVE trial observed two sequential commits and passing CI
  under one standing allowance; both semantic acceptances remained partial
  due to missing named-test evidence. It is not a native-versus-managed
  benchmark. PR #88 adds an isolated CI identity validator, not full evidence
  acquisition or acceptance.

## Next validation: Native Cognitive Delegation

Use fresh, separately authorized equivalent sandbox fixtures at fixed bases.
First verify actual native tool availability/account and standalone native
configuration; then compare the same bounded goal, test contracts and
deliverables with the existing managed route. Preserve the protected fixture
and old grants; no cross-route reuse of a live grant. Do not assume equal
provider capability or speed. Record model/effort, environment, observed
model submissions (not logical worker turns), native tool calls when visible,
elapsed time, observable costs/usage, accepted results, changed scope,
unresolved effects, intervention count and evidence completeness. Unknown
metrics remain unknown. Repetitions and order balancing are needed before
generalizing performance. A single paired smoke can establish feasibility.
Separate raw execution quality from acceptance evidence; use equivalent
independent checks for both modes. Evaluate continuity after execution,
not just whether one chat produced a commit.

Keep AR4e's independent evidence work; prioritize the native standalone
capability and comparison before widening the managed action loop.
Only then consolidate the shared activity interface and optional routing
using proven existing components. No runtime, security setting, existing
grant, or mission state changes are authorized by this document.
