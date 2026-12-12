# Architecture Reset addendum — companion workspace, not JSON-only intelligence

Status: owner direction recorded; design decision, not new execution authority.
Baseline: AR2b 6cd5e585841850e33a72d70b9264c839a49d64f2, CI 48967951209 successful.
This amends the AR0 design, specifically its provider/adapter and cognition assumptions.

## Product decision

ChatGPT is a capable working environment as well as a model provider. CWA is an
adapter to that environment, not merely a way to call a text model. Preserve the
companion's own conversation, personality, memory where supported, ability to
research public information, inspect code using available tools, reason about
images and documents, and produce useful artifacts. Do not rebuild a weaker
copy of every product-native capability inside AgentRelay. Do not conflate
available tools in one account/chat with those in another.

Use plain-language intent and visible activity/results as the product interface.
The person should not need to choose a transport, paste a digest, or manage
several worker conversations to accomplish ordinary work. Disclose material
choices: what data leaves the device, which account or repository can be acted
on, whether an operation is independently verified, and whether an effect is
still uncertain. Escalate missing authority and genuine blockers, not every
implementation detail. A user should be able to inspect the original evidence
and stop future activity.

## Existing routes and trust boundaries

- Native persistent companion chat (gateway_personality.py): conversation
  identity and continuity. Protected personality currently blocks attachment
  fields and validates text-only responses. This is an implementation limitation,
  not the intended product boundary.
- TrustedNativeWorkers (gateway_trusted_workers.py): explicit owner-scoped
  native work with separate registered chats and accounts. The source already
  states that Host routing is not connector sandboxing. Retain this route;
  do not silently route a protected repository through it.
- Gateway scoped cognition / execution: Host-owned capabilities, claims,
  deterministic identities, bounded reads/writes, committed receipts and
  independent evidence. The temporary chat's plugin isolation is a deployment
  assumption, not an attestation. This route should remain narrow where
  enforceable restrictions are required.
- Native persistent durable cognition remains separate from the current
  protected temporary transport; do not force all companion conversation into
  temporary JSON-only turns. Route selection is Host-owned, not a model-created
  privilege or a fallback after ambiguity.

A native chat may be useful for deep research and synthesis; proposals and
reports are untrusted until independently evidenced where needed. A chat with
write-capable connectors cannot be turned into a read-only sandbox by an
instruction alone. If the actual provider/account capability cannot be bounded
to the authorized scope, do not claim that it can. Require a separately
configured capability-limited environment or explicit acceptance of the actual
trust boundary, with no broadening of protected-repository routes.

## Multimodal evidence and uploads

Observed at CWA v0.4.2:
- README.md lines 105–113: BrowserlessHTTPClient.send supports media tuples
  (bytes, filename). The README's published v0.4.0 E2E records three Markdown
  attachments; it is not proof of every current image/file/tool combination.
- browserless_http.py lines 376–441: native file upload and media handling.
- legacy_client_core.py line 2612: media upload occurs before generation
  dispatch; browserless_http.py lines 645–675 acknowledge the prepared
  generation request. A generation ACK alone cannot authorize earlier uploads.
- The existing protected Gateway intentionally excludes media. No change
  to that enforcement is admitted by this addendum.

For future rich scoped turns, reuse the existing receipt model with an explicit
Host-owned attachment manifest (exact bytes/digests, MIME/filename, recipient,
purpose, resource scope and size limits). Separate file-upload admission from
generation admission. Validate and reserve before each actual outbound upload,
including redirects/other destinations if supported; bind the resulting media
receipt to the exact generation claim. Avoid path traversal, symlinks and
unintended private-file disclosure; no raw contents or signed URLs in public logs.
Unknown uploads or generation effects are historical unknowns, not a retry
permit. Revocation cannot retroactively erase already uploaded bytes or stop an
already admitted provider operation. If the adapter lacks a suitable pre-upload
boundary, keep protected uploads disabled until it can be proven. For native
research, use its actual explicit authorization and trust boundary, not an
invented protected-media claim.

## AR3a — evidence survives review

Preserve the current formal completion and acceptance gates. A terminal
non-completed agency mission with exact previously observed remote source,
lineage, path delta, workflow evidence, and unchanged local checkpoint should
project a historical artifact to the same authorized objective. Reconstruct from
the existing journal in the caller's transaction, not a new store.

Expose only bounded metadata: repository identity, original branch/base/head,
tree, changed paths, observation/checkpoint references, historical verification
kind, review state/action, acceptance and integration state. No raw source or
private model rationale. Current remote existence is unknown without a new
authorized observation. A passing workflow is not a semantic certification or
proof of test independence. A missing or inconsistent checkpoint is not verified.
Do not accept, merge, restore, resend or reissue anything from this projection.
Existing accepted-result projection stays compatible.

Next AR3 slices: reconcile exact existing artifacts before another developer
mutation; permit the single evidence-based goal assessment without a redundant
preliminary veto only after proving equivalent or stronger completion gates.
No automatic acceptance from CI; no automatic repeat on paraphrase. Keep a
negative semantic outcome and genuine uncertainty visible. AR3a does not solve
the historical #23 review rationale or prevent every future repeat by itself.

## Validation and future experiment

Compare paired same-intent tasks with identical resource boundaries: existing
text-only path vs native rich research plus Host verification when appropriate.
Measure usefulness of artifact, completeness/correctness, time, model calls,
human interventions, unsupported assertions, missed attachments and unauthorized
effects. Use source-grounded checks and a held-out task set; one success is
feasibility only. Include a no-new-effect control and revocation at upload and
generation boundaries. Don't claim that a rich chat automatically has the same
plugins, account access, permissions or tool capabilities as this conversation.

This addendum deliberately does not enable new native accounts, broaden
connector privileges, upload private files, run live tasks or modify CWA.
