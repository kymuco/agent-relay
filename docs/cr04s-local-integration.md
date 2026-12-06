# CR-04s1 — Codexia response integration candidate (internal)

**Exact AgentRelay base:** `dd8cfbab28e7113f3b5584179bd9362ee13b8709`.
This local-only candidate supersedes the narrow escape-wrapper proposal in PR #4.
Do not apply on top of PR #4. Do not publish the transferred Codexia code without the owner's separate distribution authorization. No credentials included.

## Source and evidence

The supplied DW9.2A transfer ZIP contained a manifest for 22 files. All sizes and SHA-256 values and the standalone handoff bytes were independently checked. The full original Codexia source baseline and separate Supervisor v1.6.4 were not available here; source provenance is recorded as supplied. The original extracted DW8.9 decoder and portable `cwa_response.py` are copied unchanged (including original license). `parse_json` accepts raw JSON or exactly one of the three original display envelopes. The response is not rewritten. Existing character cap 16000 is retained; explicit 64000 UTF-8 byte cap allows four-byte characters. The decoder rejects duplicate keys, nonfinite values, surplus text, nested envelopes and invalid UTF-8. It does not validate AgentRelay actions or grant authority.

## Bounded integration

Only the experimental native `collaboration.dynamic_negotiation` temporary Instant route changes. The existing negotiation claim/debit creates a record in an additive `dynamic_cwa_responses` table in the SAME ledger database. The claim and its snapshot hash are bound atomically, then the exact outbound prompt hash is CAS-bound before one send. The existing SSE checks are preserved; a submitted user message ID and assistant ID are required. No canonical readback is claimed for temporary chats. A native stream receipt retains raw UTF-8 bytes, their SHA-256, IDs, prompt hash and snapshot hash. No raw response or credential is logged or published. The decoded decision is admitted by the existing action schema, live scope/ControlState, preview, budget and outbox; finish rechecks the receipt and decoded decision within the existing transaction.

After a restart a received but unconsumed receipt can be interpreted locally with no model send and no new debit. The original prompt must be reconstructed exactly and checked against its hash. Current scope and frozen state are rechecked. Production native negotiation and recovery are restricted to the objective selected for the fresh GitHub scan. A bound intent without a receipt blocks further negotiation claims for that objective, including switching to legacy mode; it is not eligible for legacy interruption recovery. This is deliberately fail-closed and may require explicit operator closure of a blocked objective. The old non-temporary recovery behavior is otherwise preserved. For valid stream receipts, one separate, budgeted repair is possible for an actual JSON syntax exception or an existing strictly classified incomplete decision. The repair is bound to the prior raw and prompt digests and unchanged snapshot, not to a new objective. Invalid identity, duplicate keys, nonfinite values, overflow, ambiguous transport and invalid action/scope are not repaired. Unknown malformed presentation shapes remain terminal. A second repair is not allowed. No schema is widened.

The stream receipt is evidence from the trusted local adapter, not an authenticated independent provider ACK. It does not prove server-side tool isolation or canonical finality. Raw response storage is local sensitive data in the existing SQLite profile DB; normal profile access controls/backups apply. Hash checks detect inconsistency, not an attacker able to rewrite all local state.

## Persistent chats / Supervisor

The pinned CWA `response_integrity.py` already provides read-only exact canonical active-branch final text checks by conversation, submitted user and assistant message ID, with bounded GET retries and no POST replay. `messages.py` walks the current parent chain and reverses it, with `include_empty=True` preserving empty projected messages and `limit` selecting the final chronological window. `conversation_read_v2.py` normalizes the current ordered flat branch and supports pagination. This statically confirms the API shape expected by the portable readback helper, not live completeness or equivalence of multi-part assistant text to Supervisor observations. Actual v1.6.4 Supervisor ACK source is missing. `BrowserlessHTTPClient.send` rejects canonical verification of temporary turns. Do not synthesize a Supervisor ACK, force a readback or weaken that restriction. The portable persistent readback verifier is available and tested on synthetic messages but is not wired into persistent lanes in this first slice. Existing High, legacy and Protected Gateway sends remain unchanged. Native chats with connectors still have independent provider-side effects; temporary stream evidence alone cannot establish protected Gateway authority.

## Installation / verification

Extract this internal ZIP outside the AgentRelay checkout. Stop both agents. Use Python 3.11+ and the exact baseline above. The installer verifies HEAD, pinned Git blob IDs and unchanged target files before preparing any writes. It will refuse changed baseline files or existing new-file targets. Default is read-only. `--apply` writes only the local working tree; no GitHub write, commit, push, model send or agent startup. Use a clean local branch if desired. Run the targeted tests and then the ordinary project suite before accepting. Existing CR-04a unit fixture gains the actual CWA submitted user ID and uses the native receipt route in the real negotiation fixture. No config or persistent chat ID is altered. Do not enable the experimental profile until tests and review pass.

```powershell
$repo = 'C:\Users\toumi\agentrelay-sec02f\agent-relay'
python .\apply_cr04s.py --repo $repo
python .\apply_cr04s.py --repo $repo --apply
cd $repo
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_codexia_cwa_response.py' -v
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_cwa_decision_receipts.py' -v
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_cr04s_native_negotiation.py' -v
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_cwa_cognitive_profiles.py' -v
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

The 13 transferred tests and 8 new receipt tests ran successfully offline. The five tests using actual AgentRelay negotiation fixtures and full repository regression have not run here: GitHub connector supplied inspected source excerpts and exact blob hashes, but the execution sandbox cannot resolve github.com to obtain a full checkout. The installer is a candidate integration, not merged or live accepted. A separate exact-base local check and test run are required. No live send, GitHub write or Telegram effect was performed. Do not rebrand this as a finished shared runtime. Next: review actual Supervisor v1.6.4 and ACK persistence for persistent chats, and then explicitly migrate remaining JSON consumers. Keep Gateway isolation and legacy defaults intact until a separate proven replacement.
