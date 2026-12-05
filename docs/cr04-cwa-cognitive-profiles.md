# CR-04a — native CWA cognitive profiles (experimental)

Basis: GPT-6.2 Instant (`gpt-6-2`, no reasoning effort) and GPT-6.2 High
(`gpt-6-2-thinking`, extended effort) were observed by the owner in CWA
Direct HTTP temporary-chat probes. The continuation/latency probe also
observed SSE completion and same-conversation context in both modes.
Temporary-chat self-reports indicated memory and connected apps were absent;
these reports are not independent proof of connector isolation.

## Runtime contract

- Default native behavior remains GPT-6 High, including existing conversation
  IDs. Select `CWA_MODEL=gpt-6-2-thinking` and
  `CWA_REASONING_EFFORT=high` to move persistent native lanes to GPT-6.2.
- Personality, Coordinator and Developer keep their separate durable chat
  identities and existing clients. No chat reset, account migration or state
  deletion is performed. Caller model overrides cannot change the selected High
  profile.
- Explicit `CWA_DECISION_MODE=temporary-instant` enables only
  `collaboration.dynamic_negotiation` in a native GPT-6.2 High profile with
  dynamic cognition enabled. The existing independent collaboration client is
  reused; the chat is new for each call. No persistent ID, attachment or
  caller-selected model is accepted on that route.
- A returned proposal needs a matching observed model, a new temporary turn,
  bounded text matching the delivered stream, an observed SSE done marker and
  stop status. Missing or contradictory evidence fails closed; no fallback
  or resend in the adapter. The existing Host ledger still owns decision
  parsing, scope, budget, control admission and publication.
- Live adapter probe: 3/3 temporary GPT-6.2 Instant turns passed stream
  admission, but all three returned the literal presentation envelope
  `<escape>{"action":"wait"}</escape>`. The native decision adapter removes
  one exact outer escape envelope around an object after checking raw stream
  equality. The provider response remains unchanged; the decision-facing
  copy alone is decoded. No general JSON repair or change to protocol checks.
  Live validation of this correction remains pending.
- This is **stream-only evidence**, not canonical GET verification. The pinned
  CWA deliberately rejects verify_final_text for temporary turns. Tool-free
  server-side authority and absence of tools cannot be inferred from the model
  choice, self-report, or an SSE marker.

## Security boundary

Trusted native profiles may have account connectors with independent write
authority. Host checks cannot revoke or intercept those provider-side effects.
Do not label them Protected Gateway. Protected profiles continue to reject
opaque CWA clients, and this native experiment cannot be enabled in them.
The existing fixed ProposalTransport is unchanged. No new execution authority,
project mapping, automatic approval, fallback or direct mutation is added.

## Admission and next steps

First validate the draft's exact CI head; then test native High using the
existing authorized chats and the Instant route only with a harmless bounded
sandbox negotiation. Inspect model/session evidence and ledger outcomes.
No protected execution grant is part of this experiment. A separate CWA
contract and independent verification of account tool isolation/finality
are required before replacing the protected model transport. Other decision
purposes require explicit review rather than wildcard routing by JSON format.
