"""Durable formal dialogue cognition, with current authority checked at settlement."""
from types import SimpleNamespace

from cognitive_response_contract import bind_intent, require
from collaboration_protocol import encode, decode
from collaboration_cognitive_runtime import enabled, transaction
from cwa_decision_receipts import render_prompt
from gateway_isolation import isolated
from project_cognitive_runtime import install, fresh_exchange
import collaboration_shared as shared
import collaboration_tasks as tasks
import collaboration_initiative as initiative

PURPOSE = "collaboration.dialogue"


def startup(db, durable):
    if durable:
        install(db)
        db.execute("""CREATE TABLE IF NOT EXISTS formal_cognitive_claims (
            event_id TEXT PRIMARY KEY, snapshot BLOB NOT NULL)""")
        db.execute("""UPDATE dialogue_turns SET state='interrupted' WHERE state='claimed'
            AND NOT EXISTS (SELECT 1 FROM project_cognitive_responses r
                WHERE r.purpose=? AND r.attempt_id=dialogue_turns.event_id
                AND r.receipt IS NOT NULL)""", (PURPOSE,))
        # A claimed repair survives only with its corresponding claimed turn
        # and exact saved repair snapshot. Other uncertain repairs stay blocked.
        for sid,root,attempt in db.execute("SELECT dialogue_id,root_id,attempt FROM negotiation_recovery WHERE state='claimed'").fetchall():
            matches=[]
            for (raw,) in db.execute("""SELECT s.snapshot FROM formal_cognitive_claims s
                JOIN dialogue_turns t ON t.event_id=s.event_id
                WHERE t.dialogue_id=? AND t.state='claimed'""",(sid,)):
                claim=decode(raw)
                repair=claim.get("recovery") or {}
                if repair.get("root_id")==root and repair.get("attempt")==attempt:
                    matches.append(claim)
            if len(matches)!=1:
                db.execute("UPDATE negotiation_recovery SET state='blocked',reason='interrupted' WHERE dialogue_id=?",(sid,))
    else:
        db.execute("UPDATE dialogue_turns SET state='interrupted' WHERE state='claimed'")


def save_claim(db, claim):
    db.execute("INSERT INTO formal_cognitive_claims VALUES (?,?)",
               (claim["trigger_id"], encode(claim)))
    return claim


def source(db, claim):
    eid = claim["trigger_id"]
    return (db.execute("SELECT state,dialogue_id FROM dialogue_turns WHERE event_id=?", (eid,)).fetchone()
            == ("claimed", claim["dialogue_id"])
            and db.execute("SELECT snapshot FROM formal_cognitive_claims WHERE event_id=?", (eid,)).fetchone()
            == (encode(claim),))


def live(db, lane, claim, *, generation, owners, development_enabled=False,
         shared_work_enabled=False, shared_integration_enabled=False):
    if not source(db, claim) or owners is None or claim["generation"] != generation:
        return False
    sid = claim["dialogue_id"]
    row = db.execute("""SELECT thread,peer,owner,goal,used,max_turns
        FROM dialogues WHERE id=? AND generation=? AND state='active'
        AND started<=? AND deadline>?""", (sid,generation,int(lane.clock()),int(lane.clock()))).fetchone()
    if (not row or row[2] not in owners or row[:2] != (claim["thread"],claim["peer"])
            or row[0] not in lane.store.threads or row[3] != claim["goal"]
            or row[5]-row[4] != claim["remaining"]):
        return False
    common = shared.session(db,sid)
    expected = claim.get("shared")
    plan = None
    if common is not None:
        if not expected or not common["ready"]:
            return False
        # The first trigger consumes start_used in the claim transaction.
        if claim["trigger"] == "shared_mission_started":
            if not common["start_used"] or common["start_id"] != claim["trigger_id"]:
                return False
            expected = {**expected, "start_used":True}
        if common != expected or int(lane.clock()) >= common["manifest"]["deadline"]:
            return False
        caps = initiative.capabilities(None,False)
        extra,plan = tasks.context(db,common,shared_work_enabled and
                                   ("base" not in common["manifest"] or shared_integration_enabled))
        caps.update(extra)
    else:
        if expected is not None:
            return False
        details = initiative.info(db,sid)
        caps = initiative.capabilities(details,development_enabled)
        if claim["trigger"] == "local_mission_terminal" and (
                not details or details["terminal"] != claim["fact"]
                or details["terminal_id"] != claim["trigger_id"]):
            return False
    if caps != claim["capabilities"] or plan != claim.get("plan"):
        return False
    if claim.get("event") is not None:
        event = claim["event"]
        if db.execute("SELECT body FROM events WHERE event_id=? AND direction='in' AND outcome='applied'",
                      (event["event_id"],)).fetchone() != (encode(event),):
            return False
    repair = claim.get("recovery")
    if repair and db.execute("""SELECT root_id,attempt,state FROM negotiation_recovery
             WHERE dialogue_id=?""",(sid,)).fetchone() != (repair["root_id"],repair["attempt"],"claimed"):
        return False
    return True


def pending(lane):
    with transaction(lane) as db:
        row = db.execute("""SELECT s.snapshot FROM dialogue_turns t
            JOIN project_cognitive_responses r ON r.attempt_id=t.event_id AND r.purpose=?
            LEFT JOIN formal_cognitive_claims s ON s.event_id=t.event_id
            WHERE t.state='claimed' AND r.receipt IS NOT NULL ORDER BY t.rowid LIMIT 1""",
            (PURPOSE,)).fetchone()
        if not row:
            return None
        raw=row[0]
        require(type(raw) is bytes and 0 < len(raw) <= 2000000,"formal_claim_missing")
        claim=decode(raw)
        require(type(claim) is dict and encode(claim)==raw and source(db,claim),"formal_claim_changed")
        return claim


def claim_or_pending(host, lane, generation, **policy):
    if enabled(host):
        require(lane.durable and not isolated(host),"formal_cognition_disabled")
        claim=pending(lane)
        if claim is not None:
            return claim
    return lane.claim(generation,**policy)


def exchange(host,lane,claim,prompt,client,*,generation,forbidden_ids,policy):
    require(enabled(host) and lane.durable and not isolated(host),"formal_cognition_disabled")
    wire=render_prompt(prompt)
    intent=bind_intent(attempt_id=claim["trigger_id"],purpose=PURPOSE,generation=generation,
        snapshot_bytes=encode(claim),wire_prompt=wire,mode="fresh-persistent-high",
        max_chars=16000,max_bytes=16000)
    ack,receipt=fresh_exchange(host,lambda **kw:transaction(lane,**kw),intent,set(forbidden_ids),
        wire,client,live=lambda db,_:live(db,lane,claim,generation=generation,**policy),
        source=lambda db:source(db,claim))
    # Keep legacy format repair behavior: raw verified response is interpreted
    # by the original runner after this transaction, never a new send permit.
    with transaction(lane) as db:
        require(not db.execute("SELECT 1 FROM dialogue_turns WHERE conversation_id=?",
                               (receipt.observation.conversation_id,)).fetchone(),"formal_conversation_reused")
    return SimpleNamespace(text=receipt.observation.raw,
        conversation=SimpleNamespace(conversation_id=receipt.observation.conversation_id))
