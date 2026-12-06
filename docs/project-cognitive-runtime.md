# Native project cognitive runtime

CWA 0.4.2 is the installed dependency. The native temporary Instant negotiation
receipt remains unchanged. Set CWA_PROJECT_COGNITION_MODE=durable-high only in a
native GPT-6.2 Thinking High project profile with project intent cognition enabled.
Default legacy retains the existing behavior, including the Protected Gateway.
The protected route must not be switched to CWA: text instructions cannot enforce
server-side tool isolation.

Four existing project lanes share one record contract and local SQLite journal:
intent interpretation, planning, knowledge consolidation, peer direction.
There is no extra scheduler or authority. The existing lane claims, grants,
budget, admission, settlement, outbox and publication fences remain authoritative.

* Bind exact claim and rendered prompt before sending, while control generation
  and lane scope are live. A reserved turn is not a reusable send permission.
* Commit the CWA pre-dispatch identity under the existing ControlState fence,
  with FULL synchronous storage and exact claim revalidation.
* Successful exact BrowserlessHTTPClient canonical verification plus matching
  model, effort and message identities is required. Store bounded raw bytes before
  strict JSON decoding and lane-specific schema validation. The caller still owns
  settlement. A saved receipt is not an execution grant.
* At restart preserve claimed turns with a saved receipt. Re-enter only local
  interpretation under the original claim and current policy. All other reserved
  turns become interrupted; never replay ambiguous generation. Invalid or stale
  receipts cannot create a new send permit. No discovery of unknown provider
  conversations after loss of the raw receipt is claimed.

The database is local trusted storage. Raw responses may contain private context:
back up the existing profile ledger before first enablement, keep it local, and
do not publish the receipt table. The schema is additive. Stop may race with an
already admitted generation after ACK, but the existing settlement fence still
rejects stale effects. This is not remote cancellation or server tool isolation.
## Persistent mission transport

Native mission observation/review turns that already have a registered mission
conversation now opt in to CWA 0.4.2 stalled-stream reconciliation. This uses
bounded canonical GET observations of the same submitted request, not a new
model generation. Existing fresh turns, goal assessments (including attachment
mode), and stateless Protected Gateway calls keep their existing behavior.
This is in-process transport recovery only. Mission durable receipt settlement
across process restart and developer/protected transport migration are not
implemented by this change.
