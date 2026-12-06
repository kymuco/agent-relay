"""NA-08.8.2: local, bounded negotiation repair; never replay a remote event."""
from collaboration_protocol import encode, decode, new_id

MAX_REPAIRS = 2
# Only fixed, locally generated codes are persisted or supplied to cognition.
CODES = frozenset({
    "initiative_format", "capability_denied", "task_plan_format",
    "task_decision_format", "review_proposal_format", "plan_fields",
    "plan_tasks", "task_fields", "task_overlap", "plan_not_admitted",
    "plan_decision_denied", "plan_identity", "plan_digest",
    "plan_mismatch", "format_failed", "plan_rejected_by_host",
    "actionable_ignore", "identity_failed", "transport_failed",
    "discarded", "interrupted", "recovery_context_changed",
})


def safe_code(value, fallback="initiative_format"):
    return value if isinstance(value, str) and value in CODES else fallback


def initialize(db, *, durable=False):
    db.execute("""CREATE TABLE IF NOT EXISTS negotiation_diagnostics (
        event_id TEXT PRIMARY KEY, dialogue_id TEXT NOT NULL,
        reason TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS negotiation_recovery (
        dialogue_id TEXT PRIMARY KEY, root_id TEXT NOT NULL,
        attempt INTEGER NOT NULL, state TEXT NOT NULL,
        reason TEXT NOT NULL, snapshot BLOB NOT NULL)""")
    # A claimed repair may have been submitted before a crash. Never replay it.
    if not durable:
        db.execute("""UPDATE negotiation_recovery SET state='blocked',
            reason='interrupted' WHERE state='claimed'""")


def actionable(caps):
    return any(k in caps for k in ("propose_task", "accept_task", "counter_propose"))


def eligible(claim):
    common = claim.get("shared")
    return bool(common and "work_paths" in common["manifest"]
                and (claim.get("plan") or {}).get("state") != "accepted")


def finish(db, claim, outcome, reason, valid, used, limit):
    eid = claim["trigger_id"]
    sid = claim["dialogue_id"]
    repair = claim.get("recovery")
    if reason:
        db.execute("INSERT OR REPLACE INTO negotiation_diagnostics VALUES (?,?,?)",
                   (eid, sid, safe_code(reason, outcome)))
    if not eligible(claim):
        return
    retryable = valid and (outcome in ("format_failed", "plan_rejected_by_host")
                           or (outcome == "ignore" and actionable(claim["capabilities"])))
    if retryable:
        attempt = repair["attempt"] if repair else 0
        root = repair["root_id"] if repair else eid
        state = "pending" if attempt < MAX_REPAIRS and used < limit else "blocked"
        snapshot = dict(claim)
        snapshot.pop("recovery", None)
        # No failed model output is retained or sent back. This is the original
        # bounded, host-built observation, not a new authorization.
        db.execute("""INSERT OR REPLACE INTO negotiation_recovery
            VALUES (?,?,?,?,?,?)""",
                   (sid, root, attempt, state,
                    safe_code(reason or "actionable_ignore"), encode(snapshot)))
    elif repair:
        state = "done" if valid and outcome in ("reply", "propose_task", "accept_task",
                                              "counter_propose", "ignore", "stop") else "blocked"
        db.execute("""UPDATE negotiation_recovery SET state=?,reason=?
            WHERE dialogue_id=? AND state='claimed'""",
                   (state, safe_code(reason or outcome, "discarded") if state == "blocked"
                    else "recovered", sid))
    elif valid and outcome in ("reply", "propose_task", "accept_task", "counter_propose"):
        # A new independently admitted event can resolve an earlier blocked chain.
        db.execute("""UPDATE negotiation_recovery SET state='done',reason='recovered'
            WHERE dialogue_id=? AND state='blocked'""", (sid,))


def claim(db, sid, common, caps, plan, generation, remaining, enabled):
    row = db.execute("""SELECT root_id,attempt,reason,snapshot FROM negotiation_recovery
        WHERE dialogue_id=? AND state='pending'""", (sid,)).fetchone()
    if row is None:
        return None
    root, attempt, reason, snapshot = row
    saved = decode(snapshot)
    if (not enabled or not common or not common["ready"]
            or saved["generation"] != generation
            or saved["shared"]["digest"] != common["digest"]
            or saved["capabilities"] != caps or saved["plan"] != plan
            or (plan or {}).get("state") == "accepted"
            or attempt >= MAX_REPAIRS or remaining < 0):
        db.execute("""UPDATE negotiation_recovery SET state='blocked',
            reason='recovery_context_changed' WHERE dialogue_id=?""", (sid,))
        return None
    eid = new_id()
    db.execute("INSERT INTO dialogue_turns VALUES (?,?,?,NULL,NULL)", (eid, sid, "claimed"))
    db.execute("UPDATE dialogues SET used=used+1 WHERE id=?", (sid,))
    db.execute("""UPDATE negotiation_recovery SET state='claimed',attempt=?
        WHERE dialogue_id=?""", (attempt+1, sid))
    saved.update(trigger_id=eid, shared=common, capabilities=caps, plan=plan,
                 remaining=remaining, recovery=dict(root_id=root, attempt=attempt+1, reason=reason))
    return saved


def describe(db, sid):
    last = db.execute("""SELECT t.state,n.reason FROM dialogue_turns t
        LEFT JOIN negotiation_diagnostics n ON n.event_id=t.event_id
        WHERE t.dialogue_id=? ORDER BY t.rowid DESC LIMIT 1""", (sid,)).fetchone()
    row = db.execute("""SELECT attempt,state,reason FROM negotiation_recovery
        WHERE dialogue_id=?""", (sid,)).fetchone()
    parts = []
    if last:
        parts.append("Last decision: " + last[0] + (" / " + last[1] if last[1] else ""))
    if row:
        parts.append(f"Recovery: {row[1]} · {row[0]}/{MAX_REPAIRS} · {row[2]}")
    return " · ".join(parts)
