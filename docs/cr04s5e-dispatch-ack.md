# CR-04s5e — Durable Dispatch ACK (native temporary negotiation)

Internal local-only candidate, on the exact CR-04s4 working tree at HEAD `dd8cfbab28e7113f3b5584179bd9362ee13b8709`. Requires the accepted Unified CWA d4b, not the original installed CWA. Keep all agents stopped. No repository publication or credential handling. No change to persistent High, legacy negotiation, Protected Gateway, transport, decoder, or application schema/authority. Existing SQLite ledger remains authoritative.

## Contract

1. Existing `claim` transaction reserves the turn and charges the budget; new records explicitly require an ACK. `bind_prompt` CAS-binds the exact rendered prompt before invoking CWA.
2. Host supplies `on_dispatch_identity` only through the native temporary negotiation route. The callback requires a fresh temporary request (`conversation_id=None`, distinct bounded parent and user IDs). `ControlState.admit` serializes the short durable transaction against stop/resume. The claim, current scope, snapshot, frozen state and exact bound prompt are checked again. Previously used user identity is rejected. SQLite `synchronous=FULL`, durable journal mode, `BEGIN IMMEDIATE`, CAS and commit precede returning `None` to CWA. No network under the control lock. CWA d4b enforces callback-before-generation; a raised exception blocks the generation POST. Preparatory network operations are not prevented. Stop after ACK may race with already-authorized POST; existing post-response Host admission still prevents stale effects. This is not cancellation or cross-process exclusivity.
3. ACK stores user ID in the existing row and adds `dispatch_required`, `dispatch_parent_message_id` and `dispatch_sha256`. Hash binds turn, snapshot, prompt and prepared IDs, not provider acceptance. New raw receipts require this ACK and exact submitted user identity; the newly returned temporary conversation and assistant IDs are still checked by the existing native adapter and receipt path. `_read` checks the ACK digest again before local recovery, format handling or finish. No action is executed by parsing/ACK.
4. The additive migration marks pre-existing rows as legacy stream-only (`dispatch_required=0`); never fabricates ACKs. Old completed/pending raw receipts retain their previous interpretation path. No new send or new receipt may be attached to a legacy row. A bound attempt with no receipt stays unresolved, whether it has an ACK or not. No resend, no automatic temporary readback, no bypass by switching profiles. Existing one-repair budget and Host admission remain unchanged.

Local DB is trusted; a hash is not cryptographic attestation against an attacker able to rewrite it and its metadata. Backup the local ledger before first runtime startup; migration happens when Negotiation initializes, not during source installation. Existing runtime is single-host; no claim of multi-process migration/execution fencing. No server-side tool isolation claim.

## Install (PowerShell, separate extracted directory)

```powershell
$repo = 'C:\Users\toumi\agentrelay-sec02f\agent-relay'
$py = "$repo\.venv\Scripts\python.exe"
$candidate = 'W:\dev\cwa-unified-d4b-candidate'
& $py -B .\apply_cr04s5e.py --repo $repo
# Only if CHECK OK:
& $py -B .\apply_cr04s5e.py --repo $repo --apply
cd $repo
$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = $candidate
    & $py -B -c "import chatgpt_web_adapter; print(chatgpt_web_adapter.__file__)"
    foreach ($pattern in @('test_cr04s5e_dispatch_ack.py','test_cwa_decision_receipts.py','test_cr04s_native_negotiation.py','test_cwa_cognitive_profiles.py','test_codexia_cwa_response.py')) {
        & $py -B -m unittest discover -s tests -p $pattern -v
        if ($LASTEXITCODE -ne 0) { throw "Failed: $pattern" }
    }
    & $py -B -m unittest discover -s tests -q
    Write-Host "Exit code: $LASTEXITCODE"
} finally { $env:PYTHONPATH = $previousPythonPath }
```

Installer checks all pinned prior file hashes (LF-normalized), HEAD and exact anchors before any writes, and refuses existing new-file targets. It modifies only source/tests/doc; no DB or configuration is opened or altered. Do not enable a live agent after offline tests without a separate acceptance step. Old CWA lacks this callback and is not an approved transport. The source package includes no auth or private state. Do not push the transferred internal code.

## Evidence

Before this change user confirmed AgentRelay 1374 tests PASS with d4b and CWA live core acceptance PASS. This candidate: 37 standalone local test methods PASS (16 new ACK tests, 8 updated receipt tests and 13 unchanged decoder tests) using SQLite fixtures and simulated control/transport failures, including rollback at commit boundary. Three additional tests (two actual negotiation fixture methods and one profile method) are prepared but NOT executed in the full AgentRelay checkout here. The complete checkout is unavailable locally. Expected local focused total 52 methods (16+8+7+8+13); expected full suite 1393 methods, subject to actual collection. No live calls, no external writes. Previous SSE recovery live case remains NOT_EXERCISED. This slice is not shared cognitive-layer migration or persistent-chat restart recovery.
