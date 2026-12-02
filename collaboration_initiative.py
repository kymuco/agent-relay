"""Durable initiative triggers and single native-mission bridge.

Use the same SQLite transaction as the dialogue claim/outbox. The separate
NA-07 database is not a distributed transaction: reserve before calling
MissionStore, then reconcile by the exact original human message identity.
Never invent a Telegram message or replay a reserved launch.
"""
from __future__ import annotations

from contextlib import closing
from collaboration_protocol import ProtocolError, new_id, encode, decode
from collaboration_capabilities import available


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS initiatives (
        dialogue_id TEXT PRIMARY KEY, owner_message_id INTEGER UNIQUE NOT NULL,
        start_id TEXT UNIQUE NOT NULL, start_used INTEGER NOT NULL DEFAULT 0,
        work BLOB, launch_state TEXT NOT NULL DEFAULT 'unused', mission_id TEXT,
        terminal BLOB, terminal_id TEXT UNIQUE, terminal_used INTEGER NOT NULL DEFAULT 0)""")


def register(db,sid,message_id,work):
    if type(message_id) is not int or message_id<=0:
        raise ProtocolError("initiative_origin")
    if db.execute("SELECT 1 FROM initiatives WHERE owner_message_id=?",(message_id,)).fetchone():
        raise ProtocolError("initiative_origin_used")
    db.execute("INSERT INTO initiatives(dialogue_id,owner_message_id,start_id,work) VALUES (?,?,?,?)",
               (sid,message_id,new_id(),encode(work) if work is not None else None))


def info(db,sid):
    row=db.execute("""SELECT start_id,start_used,work,launch_state,mission_id,terminal,terminal_id,terminal_used,
        owner_message_id FROM initiatives WHERE dialogue_id=?""",(sid,)).fetchone()
    if not row:
        return None
    return dict(start_id=row[0],start_used=row[1],work=decode(row[2]) if row[2] else None,
                launch_state=row[3],mission_id=row[4],terminal=decode(row[5]) if row[5] else None,
                terminal_id=row[6],terminal_used=row[7],message_id=row[8])


def trigger(db,sid,details):
    if details is None:
        return None
    if not details["start_used"]:
        db.execute("UPDATE initiatives SET start_used=1 WHERE dialogue_id=?",(sid,))
        return details["start_id"],"goal_started",None
    if details["terminal_id"] and not details["terminal_used"]:
        db.execute("UPDATE initiatives SET terminal_used=1 WHERE dialogue_id=?",(sid,))
        return details["terminal_id"],"local_mission_terminal",details["terminal"]
    return None


def capabilities(details,enabled):
    return available(initiative=details is not None,development=bool(enabled and details
        and details["work"] is not None and details["launch_state"]=="unused"))


def reserve_development(db,sid):
    if db.execute("""UPDATE initiatives SET launch_state='ready' WHERE dialogue_id=?
        AND work IS NOT NULL AND launch_state='unused'""",(sid,)).rowcount!=1:
        raise ProtocolError("development_not_authorized")


def claim_launch(dialogues,generation,owners):
    now=int(dialogues.clock())
    with closing(dialogues.store.connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        rows=db.execute("""SELECT d.id,d.owner,d.goal,d.deadline,i.owner_message_id,i.work,d.thread
            FROM dialogues d JOIN initiatives i ON i.dialogue_id=d.id
            WHERE d.state IN ('active','exhausted') AND d.generation=? AND d.deadline>?
            AND i.launch_state='ready' ORDER BY d.rowid""",(generation,now)).fetchall()
        for sid,owner,goal,deadline,msg,work,thread in rows:
            if owner not in owners or not work:
                db.execute("UPDATE initiatives SET launch_state='blocked' WHERE dialogue_id=?",(sid,))
                continue
            db.execute("UPDATE initiatives SET launch_state='claimed' WHERE dialogue_id=?",(sid,))
            return dict(dialogue_id=sid,owner=owner,goal=goal,deadline=deadline,message_id=msg,
                        work=decode(work),thread=thread,generation=generation)
    return None


def launch_result(dialogues,claim,state,mission_id=None):
    with closing(dialogues.store.connect()) as db,db:
        return bool(db.execute("""UPDATE initiatives SET launch_state=?,mission_id=?
            WHERE dialogue_id=? AND launch_state='claimed'""",
            (state,mission_id,claim["dialogue_id"])).rowcount)


def observe_local_missions(dialogues,lookup):
    """Read only matching original local mission identities, no new dispatch."""
    with closing(dialogues.store.connect()) as db:
        rows=db.execute("""SELECT d.id,d.owner,d.goal,d.thread,i.owner_message_id,i.work,i.mission_id
            FROM dialogues d JOIN initiatives i ON i.dialogue_id=d.id
            WHERE i.launch_state IN ('claimed','launched') AND i.terminal_id IS NULL""").fetchall()
    for sid,owner,goal,thread,msg,raw,mid in rows:
        work=decode(raw)
        mission=lookup(msg)
        if (not mission or mission.get("owner_user_id")!=owner or mission.get("message_id")!=msg
                or mission.get("goal")!=goal or mission.get("project")!=work["project"]
                or mission.get("repository")!=thread.rsplit("#",1)[0]
                or mission.get("criteria")!=work["criteria"]
                or (mid and mission.get("mission_id")!=mid)):
            continue
        status=mission.get("status")
        terminal=None
        if status in ("completed","expired","revoked","invalidated"):
            completion=mission.get("completion") or {}
            terminal=dict(mission_id=mission["mission_id"],status=status,
                head_sha=(mission.get("integration") or {}).get("head_sha"),
                completion=completion if status=="completed" else None)
            # Keep only small Host identity/status facts, not private evidence.
            if len(encode(terminal))>10000:
                terminal["completion"]=None
        with closing(dialogues.store.connect()) as db,db:
            db.execute("UPDATE initiatives SET launch_state='launched',mission_id=? WHERE dialogue_id=? AND launch_state IN ('claimed','launched')",
                       (mission["mission_id"],sid))
            if terminal:
                db.execute("UPDATE initiatives SET terminal=?,terminal_id=? WHERE dialogue_id=? AND terminal_id IS NULL",
                           (encode(terminal),new_id(),sid))
