"""NA-08.9.4: bounded local negotiation wake and read-only status.

Never infers peer failure, grants work, releases shared locks, replays an
ambiguous call, or changes the immutable manifest. Ordinary admitted events
and existing recovery have priority over the one quiet-time wake.
"""
from collaboration_protocol import new_id
from collaboration_negotiation_recovery import actionable

QUIET_SECONDS = 60
MAX_WAKES = 1


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS negotiation_liveness (
        dialogue_id TEXT PRIMARY KEY, marker TEXT NOT NULL,
        due_at INTEGER NOT NULL, wakes INTEGER NOT NULL,
        wake_id TEXT)""")


def facts(db, sid, thread):
    last = db.execute("""SELECT event_id,state FROM dialogue_turns
        WHERE dialogue_id=? ORDER BY rowid DESC LIMIT 1""",(sid,)).fetchone()
    running = db.execute("""SELECT 1 FROM dialogue_turns
        WHERE dialogue_id=? AND state='claimed' LIMIT 1""",(sid,)).fetchone() is not None
    repair = db.execute("""SELECT state,reason FROM negotiation_recovery
        WHERE dialogue_id=?""",(sid,)).fetchone()
    queue = db.execute("""SELECT count(*),coalesce(sum(a.event_id IS NOT NULL),0)
        FROM events e JOIN event_routes r ON r.event_id=e.event_id
        LEFT JOIN github_attempts a ON a.event_id=e.event_id
        WHERE r.thread=? AND e.direction='out' AND e.outcome='applied' AND e.sent=0""",
        (thread,)).fetchone()
    timer = db.execute("""SELECT marker,due_at,wakes,wake_id FROM negotiation_liveness
        WHERE dialogue_id=?""",(sid,)).fetchone()
    return last,running,repair,queue,timer


def claim_idle(db, *, sid, thread, peer, goal, common, plan, caps,
               generation, now, used, limit):
    if not common or "work_paths" not in common["manifest"] or not common["ready"]:
        return None
    if not actionable(caps) or (plan or {}).get("state")=="accepted" or used>=limit:
        return None
    deadline=common["manifest"]["deadline"]
    last,running,repair,queue,timer=facts(db,sid,thread)
    # Known successful prose only. A failed/ambiguous or interrupted decision
    # remains subject to the existing recovery/owner policy, not this wake.
    if (not last or last[1]!="reply" or running or queue[0]
            or (repair and repair[0] in ("pending","claimed","blocked"))
            or (timer and timer[2]>=MAX_WAKES)):
        return None
    marker=last[0]
    if timer is None or timer[0]!=marker:
        if now+QUIET_SECONDS+60>=deadline:
            return None
        db.execute("""INSERT INTO negotiation_liveness VALUES (?,?,?,0,NULL)
            ON CONFLICT(dialogue_id) DO UPDATE SET marker=excluded.marker,
            due_at=excluded.due_at WHERE negotiation_liveness.wakes=0""",
            (sid,marker,now+QUIET_SECONDS))
        return None
    if now<timer[1] or now+60>=deadline:
        return None
    eid=new_id()
    db.execute("""UPDATE negotiation_liveness SET wakes=wakes+1,wake_id=?
        WHERE dialogue_id=?""",(eid,sid))
    db.execute("INSERT INTO dialogue_turns VALUES (?,?,?,NULL,NULL)",(eid,sid,"claimed"))
    db.execute("UPDATE dialogues SET used=used+1 WHERE id=?",(sid,))
    return dict(dialogue_id=sid,thread=thread,peer=peer,goal=goal,event=None,
                trigger_id=eid,trigger="negotiation_quiet_wake",
                fact=dict(reason="actionable_plan_after_quiet_reply",previous_turn_id=marker),
                context=[],capabilities=caps,shared=common,plan=plan,
                remaining=limit-used-1,generation=generation)


def projection(db,sid,thread,common,plan,*,state,gen,generation,deadline,now,used,limit):
    """Observation only; not a reservation or a definitive peer status."""
    if not common or "work_paths" not in common["manifest"]:
        return None
    last,running,repair,queue,timer=facts(db,sid,thread)
    wakes=timer[2] if timer else 0
    def result(phase,reason,wake,check=None):
        return dict(state=phase,reason=reason,wake_on=wake,next_check_at=check,
                    deadline=deadline,wakes=wakes,remaining=max(0,limit-used),
                    thread_pending=queue[0],thread_uncertain=queue[1])
    if gen!=generation:
        return result("revoked","generation_changed","none")
    if state not in ("active","exhausted"):
        return result("closed","local_dialogue_closed","none")
    if now>=deadline:
        return result("expired","deadline_elapsed","none")
    if queue[1]:
        return result("reconciliation_required","thread_delivery_uncertain","exact_remote_receipt_or_deadline",deadline)
    if queue[0]:
        return result("waiting","thread_outbox_pending","publication_or_deadline",deadline)
    if not common["ready"]:
        return result("waiting","awaiting_join","peer_join_or_deadline",deadline)
    if (plan or {}).get("state")=="accepted":
        return result("handed_off","accepted_plan","native_work_and_integration_or_deadline",deadline)
    if running:
        return result("running","cognition_claimed","decision_return_or_deadline",deadline)
    if used>=limit or state=="exhausted":
        return result("blocked","turn_budget_exhausted","deadline_or_owner_stop",deadline)
    if repair and repair[0] in ("pending","claimed"):
        return result("recovering",repair[1],"eligible_repair_or_deadline",deadline)
    if repair and repair[0]=="blocked":
        return result("blocked",repair[1],"new_admitted_event_or_deadline",deadline)
    if last and last[1] in ("transport_failed","identity_failed","interrupted","discarded"):
        return result("blocked",last[1],"new_admitted_event_or_deadline",deadline)
    # Only describe the observed local phase; policy is rechecked on claim.
    from collaboration_tasks import context
    caps,_=context(db,common,True)
    if not common["start_used"]:
        return result("ready","initial_trigger","scheduler_or_deadline",deadline)
    if actionable(caps) and last and last[1]=="reply":
        if wakes>=MAX_WAKES:
            return result("blocked","quiet_wake_exhausted","new_admitted_event_or_deadline",deadline)
        if timer and timer[0]==last[0] and timer[1]+60<deadline:
            return result("waiting","quiet_interval","new_event_or_eligible_quiet_wake",timer[1])
        return result("waiting","awaiting_idle_observation","scheduler_or_deadline",deadline)
    if (plan or {}).get("state")=="proposed" and common["role"]=="initiator":
        return result("waiting","awaiting_plan_decision","peer_plan_decision_or_deadline",deadline)
    if common["role"]=="participant" and not actionable(caps):
        return result("waiting","awaiting_plan","peer_plan_or_deadline",deadline)
    return result("waiting","awaiting_admitted_event","new_admitted_event_or_deadline",deadline)


def describe(value):
    if value is None:
        return ""
    check=value["next_check_at"]
    return (f'Negotiation: {value["state"]} / {value["reason"]} · wake={value["wake_on"]}'
            f' · next={check if check is not None else "-"} · wakes={value["wakes"]}/{MAX_WAKES}')
