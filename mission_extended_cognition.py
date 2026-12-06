"""Existing advanced mission decisions on the shared durable native exchange.

No new attempts, scheduling, execution grants or remote checks. The original
claim and finish methods still control the authority and decision budget.
"""
from cognitive_response_contract import require
from mission_cognition import prepare_turn
from mission_cognitive_runtime import enabled, exchange_decision
from mission_goal_cognitive_runtime import transaction, _latest
from mission_accumulated import accumulated_checkpoint
from mission_continuation import checkpoint
from project_cognitive_runtime import install
from gateway_isolation import isolated

KINDS = frozenset(("recovery", "continuation", "accumulated", "native_review"))


def _select(m, kind, phase=None):
    """Return original claim view, exact purpose, attempt ID, and task number."""
    require(kind in KINDS, "extended_cognition_kind")
    if not m:
        return None
    mid = m["mission_id"]
    if kind == "recovery":
        rows = [r for r in m.get("recoveries", []) if r["state"] == "claimed"
                and (phase is None or r["phase"] == phase)]
        require(len(rows) <= 1, "extended_recovery_ambiguous")
        if not rows:
            return None
        item = rows[0]
        require(item["phase"] in ("initial", "review"), "extended_recovery_phase")
        purpose = "mission.observe.recovery" if item["phase"] == "initial" else "mission.review.recovery"
        return ({**m, "recovery_attempt": item}, purpose, mid, None)
    if kind == "continuation":
        a = m.get("continuation_preview") or {}
        if a.get("state") != "claimed" or a.get("mode") != "replan":
            return None
        return m, "mission.continuation.preview", mid, None
    if kind == "accumulated":
        task_no = 2
        a = m.get("accumulated_review") or {}
    else:
        ledger = m.get("task_ledger") or []
        if not ledger or ledger[-1]["task_no"] < 3:
            return None
        task_no = ledger[-1]["task_no"]
        a = ledger[-1].get("review") or {}
    if a.get("state") != "claimed":
        return None
    cp = a["checkpoint"]
    require(cp.get("task_no", task_no) == task_no, "extended_review_task")
    retry = a.get("recovery") or {}
    rid = retry.get("retry_id")
    require(not retry or type(rid) is str and bool(rid), "extended_review_retry")
    return (m, "mission.review.accumulated" + (".recovery" if rid else ""),
            f"{mid}:{task_no}:{rid or 'base'}", task_no)


def _claim(db, m, kind, *, phase=None):
    selected = _select(m, kind, phase)
    require(selected is not None, "extended_claim_missing")
    m, purpose, aid, no = selected
    mid = m["mission_id"]
    if kind == "recovery":
        r = m["recovery_attempt"]
        row = db.execute("""SELECT state,claimed_at,event_id,phase,original_reason
            FROM mission_cognition_recovery WHERE mission_id=? AND phase=?""",
            (mid, r["phase"])).fetchone()
        require(row and row[2:] == (r["event_id"], r["phase"], r["original_reason"]),
                "extended_recovery_claim_changed")
    elif kind == "continuation":
        row = db.execute("""SELECT state,claimed_at,checkpoint_body,mode,message_id
            FROM mission_continuation_preview WHERE mission_id=?""", (mid,)).fetchone()
        require(row and row[3] == "replan" and row[4] == m["continuation_preview"]["message_id"],
                "extended_continuation_claim_changed")
    elif kind == "accumulated":
        row = db.execute("""SELECT state,claimed_at,checkpoint_body
            FROM mission_accumulated_reviews WHERE mission_id=?""", (mid,)).fetchone()
    else:
        row = db.execute("""SELECT review_state,review_claimed_at,review_checkpoint_body,review_event_id
            FROM mission_native_tasks WHERE mission_id=? AND task_no=?""", (mid, no)).fetchone()
    require(row is not None and row[0] == "claimed" and type(row[1]) is int,
            "extended_claim_changed")
    # The canonical mission view already validates checkpoint/retry evidence.
    return (purpose, aid, *row)


def recover(db, kind, *, enabled, now):
    """Preserve only exact latest stored attempts, using the source row keys.

    Every other claimed row follows its original interrupt transition.
    No receipt is decoded or treated as authority during startup.
    """
    install(db)
    latest = "(SELECT mission_id FROM missions ORDER BY seq DESC LIMIT 1)"
    if kind == "recovery":
        db.execute(f"""UPDATE mission_cognition_recovery SET state='interrupted',
            ended_at=?,reason='restart_after_claim' WHERE state='claimed'
            AND NOT (? AND mission_id={latest} AND EXISTS (
                SELECT 1 FROM project_cognitive_responses r
                WHERE r.purpose=CASE mission_cognition_recovery.phase WHEN 'initial'
                    THEN 'mission.observe.recovery' ELSE 'mission.review.recovery' END
                AND r.attempt_id=mission_cognition_recovery.mission_id AND r.receipt IS NOT NULL))""",
            (now, int(enabled)))
        return
    if kind == "continuation":
        db.execute(f"""UPDATE mission_continuation_preview SET state='interrupted',ended_at=?
            WHERE state='claimed' AND NOT (? AND mode='replan' AND mission_id={latest}
            AND EXISTS (SELECT 1 FROM project_cognitive_responses r
            WHERE r.purpose='mission.continuation.preview'
            AND r.attempt_id=mission_continuation_preview.mission_id AND r.receipt IS NOT NULL))""",
            (now, int(enabled)))
        return
    require(kind in ("accumulated", "native_review"), "extended_recover_kind")
    table = "mission_accumulated_reviews" if kind == "accumulated" else "mission_native_tasks"
    task = "2" if kind == "accumulated" else f"{table}.task_no"
    retry = (f"(SELECT retry_id FROM mission_review_recovery "
             f"WHERE mission_id={table}.mission_id AND task_no={task})")
    field = "state" if kind == "accumulated" else "review_state"
    update = "state='interrupted',ended_at=?,reason='restart_after_claim'" if kind == "accumulated" else (
        "review_state='interrupted',review_reason='restart_after_claim'")
    args = (now, int(enabled)) if kind == "accumulated" else (int(enabled),)
    db.execute(f"""UPDATE {table} SET {update} WHERE {field}='claimed'
        AND NOT (? AND mission_id={latest} AND EXISTS (
            SELECT 1 FROM project_cognitive_responses r
            WHERE r.purpose=CASE WHEN {retry} IS NULL THEN 'mission.review.accumulated'
                ELSE 'mission.review.accumulated.recovery' END
            AND r.attempt_id={table}.mission_id || ':' || {task} || ':' || COALESCE({retry},'base')
            AND r.receipt IS NOT NULL))""", args)


def claim_or_pending(host, policy, kind):
    require(kind in KINDS, "extended_cognition_kind")
    store = host.missions
    if enabled(host):
        require(not isolated(host), "extended_cognition_gateway_denied")
        with transaction(store, write=True) as db:
            store._refresh(db, policy, int(store.clock()))
            selected = _select(_latest(store, db), kind)
            if selected is not None:
                mission, purpose, aid, _ = selected
                row = db.execute("""SELECT receipt FROM project_cognitive_responses
                    WHERE purpose=? AND attempt_id=?""", (purpose, aid)).fetchone()
                if row is not None and row[0] is not None:
                    return mission
    method = {"recovery": store.claim_recovery, "continuation": store.claim_continuation_preview,
              "accumulated": store.claim_accumulated_review, "native_review": store.claim_native_review}
    return method[kind](policy)


def turn(host, mission, generation, kind):
    cognition = host.mission_cognition
    review = kind == "continuation" or (kind == "recovery" and mission["recovery_attempt"]["phase"] == "review")
    accumulated = kind in ("accumulated", "native_review")
    if not enabled(host):
        return cognition.turn(mission, accumulated=True) if accumulated else cognition.turn(mission, review=review)
    require(not isolated(host), "extended_cognition_gateway_denied")
    phase = mission["recovery_attempt"]["phase"] if kind == "recovery" else None
    selected = _select(mission, kind, phase)
    require(selected is not None, "extended_cognition_claim")
    mission, purpose, aid, no = selected
    actual, prompt = prepare_turn(mission, cognition.agent_name, review=review,
                                  accumulated=accumulated, canonical_context=True)
    require(actual == purpose, "extended_cognition_prompt_route")

    def normalize(m):
        selected = _select(m, kind, phase)
        require(selected is not None and selected[1:] == (purpose, aid, no),
                "extended_cognition_attempt_changed")
        return selected[0]

    def policy_live(m, policy):
        if kind == "recovery":
            r = m["recovery_attempt"]
            return host.missions._recovery_live(m, r["phase"], r["event_id"], policy)
        if not policy.execution_enabled or m["used_decisions"] > m["max_decisions"]:
            return False
        if kind == "continuation":
            return checkpoint(m) == m["continuation_preview"]["checkpoint"]
        a = m["accumulated_review"] if kind == "accumulated" else m["task_ledger"][-1]["review"]
        return accumulated_checkpoint(m) == a["checkpoint"]

    return exchange_decision(host, mission, generation, purpose, aid, prompt,
        claim_for=lambda db,m: _claim(db,m,kind,phase=phase),
        policy_live=policy_live, detailed=accumulated, normalize=normalize)
