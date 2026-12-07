# PA-02 — Persistent Authority (draft implementation)

Issue #21; follows PA-01 LIVE-14. This is not live acceptance.

An explicitly owner-authorized standing Gateway parent uses the existing
AgencyStore, exact project/objective/scope receipt, debit ledger, scheduler,
planning and bounded child mission path. No expiry or cumulative admission
count is attached to the parent. Existing finite allowances are unchanged.
No migration, automatic renewal, permission expansion, fallback, merge,
peer delegation or dependent-task composition.

Bootstrap (only after regression and live configuration review):
`/project@BOT agency-gateway-stand OBJECTIVE_ID SCOPE_SHA256 [plan]`.
Default effect is isolated Gateway mission admission; optional literal
`plan` adds existing project planning authority. Revoke with the existing
`agency-revoke GRANT_ID`; project pause/resume stays separate. No implicit
grant creation from a normal message. Existing Gateway ACK and feature
requirements still apply.

Parent has explicit versioned contract and null expiry/total budget; legacy
readers fail closed. The current rolling window is 3600 seconds, at most
six mission and four planning admissions across the profile journal (including
bounded admissions). No refund, including after failure or revocation.
`agency-show` remaining values are current rolling capacity, not lifetime
budget. Children still have finite deadlines (max 30 minutes for missions,
10 minutes for standing planning); one mission slot, exact scope, dedup,
source receipt, and existing Host verification. Window policy is fixed by
the schema, not a hidden renewal. No candidate means no dispatch; inspect
`opportunities GRANT_ID` for the current reason. Idle is derived from graph
and journal rather than a second persisted activity state.

Restart reads the same receipts and debits. A time earlier than the latest
durable admission/standing issuance is denied. This cannot detect rollback
between unrecorded clock observations and does not provide a trusted clock.
Revocation/pause fences local authority; external effects already submitted
cannot be undone. Existing task/plan signal dedup prevents unchanged work
from repeating. Planning failure does not silently authorize the mission.

Tests use real local journals with controlled fixtures, not live GitHub/model
operations. LIVE-15 requires accepted results, idle restart, additional
accepted work under the same grant, and revocation; not yet performed.
