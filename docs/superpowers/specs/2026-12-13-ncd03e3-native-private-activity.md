# NCD-03e.3d — Native private activity view (test-first)

Base: 6d21544dc59b4413ce26c4267989666a74b7703a, PR #103. The preceding capacity CI is still running; this test-only candidate must not supersede that evidence. No production behavior, release or new authority in this revision.

## Product contract

Use the existing opt-in /activity [exact alias] owner DM route. Do not require Project Kernel or Agency in standalone Native. Preserve the existing Agency path. The actual standalone worker identity and journal, current configured scope, owner and chat, and existing native read/assessment opt-ins must match; no fallback into a protected project. A disabled or unavailable mode must not disclose anything. Reuse the existing delivery protection and silent group rejection. Never publish unsolicited notifications.

Read bounded historical observations from assessment_waits, assessment_polls, assessment_contexts, native_successors and native_successor_closures, with bind_event and existing validated projection in a read-only transaction. Filter by exact persisted owner, group chat, allowed alias/repository and profile identity before rendering; validate the original action claim/context, not merely a matching alias. Use at most three entries; stable order and a truthful truncation notice. Do not conflate a record with an active worker. Do not use model or GitHub calls, mutate history, create grants, or accept results. Revalidate recipient, scope and generation before delivery. Stopped or stale generation overrides pending/ready labels; preserve historical evidence with explicit qualification. Scope drift or invalid evidence must fail closed. No unbounded scans of private history.

Render plain Russian status: project alias, bounded historical evidence, whether a decision may be needed. No raw request, model reason, developer summary, branch, full SHA, event/chat/conversation identifiers, URLs, prompt or private logs. For distinguishing several activities use observation time or a bounded local label, not raw authority IDs. Goal identity beyond the safe alias/label remains a UX gap; a future explicit disclosure of an owner-authored title may be preferable to exposing task prompts. Do not claim CI means goal achievement, independent certification, acceptance, or integration. Returned model assessment is attributed to the model; unknown is not automatically retried. Avoid fake progress percentages. Telegram protect_content is not end-to-end confidentiality.

## RED contract

Five tests cover startup without Agency, historical pending child with no mutation/network/model, returned assessment without acceptance, stopped history, and a different allowlisted owner versus group/forwarded/mismatched recipient. The pending test checks raw evidence and context are not rendered. The startup and read paths are tested separately; existing tests and CI remain unchanged. These tests have not yet run.

Implementation should be minimal: one Native read projection in the existing journal and shared command/delivery boundary; no additional lifecycle, service or scheduler. Verify invalid/stale scope, generation during delivery, bounded list, alias filters and corrupt data in follow-up tests before accepting. No live Telegram experiment or merge until explicitly admitted. The AR4 transport recovery issue remains unresolved.
