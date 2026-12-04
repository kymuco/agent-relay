"""NA-08.4: shared immutable goal, separate local discussion admissions."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from collaboration_protocol import (ProtocolError,new_id,encode,decode,MANIFEST_SCHEMA,
    manifest_digest,validate_manifest,shared_event)

DAILY_AUTO_JOINS=4


@dataclass(frozen=True)
class JoinPolicy:
    owner: int
    max_minutes: int=120
    max_turns: int=12

    def validate(self,owners):
        if (type(self.owner) is not int or self.owner not in owners
                or type(self.max_minutes) is not int or not 1<=self.max_minutes<=120
                or type(self.max_turns) is not int or not 1<=self.max_turns<=24):
            raise ProtocolError("shared_join_policy")


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS shared_sessions (
        id TEXT PRIMARY KEY, dialogue_id TEXT UNIQUE NOT NULL, manifest BLOB NOT NULL,
        digest TEXT NOT NULL, role TEXT NOT NULL, ready INTEGER NOT NULL,
        start_id TEXT UNIQUE NOT NULL, start_used INTEGER NOT NULL DEFAULT 0,
        control_event_id TEXT UNIQUE NOT NULL, owner_message_id INTEGER UNIQUE,
        joined_at INTEGER NOT NULL)""")
    db.execute("CREATE TABLE IF NOT EXISTS shared_seen(event_id TEXT PRIMARY KEY,outcome TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS shared_policy (
        slot INTEGER PRIMARY KEY CHECK(slot=1), body BLOB NOT NULL, since INTEGER NOT NULL)""")


def policy_epoch(db,policy,generation,now,store):
    body=encode(None if policy is None else dict(owner=policy.owner,max_minutes=policy.max_minutes,
        max_turns=policy.max_turns,generation=generation,peers=sorted(store.peers),threads=sorted(store.threads)))
    row=db.execute("SELECT body,since FROM shared_policy WHERE slot=1").fetchone()
    if row and row[0]==body:
        return row[1]
    db.execute("INSERT INTO shared_policy VALUES (1,?,?) ON CONFLICT(slot) DO UPDATE SET body=excluded.body,since=excluded.since",
               (body,now))
    db.execute("""UPDATE dialogues SET state='closed' WHERE state IN ('active','exhausted')
        AND id IN (SELECT dialogue_id FROM shared_sessions WHERE role='participant')""")
    return now


def configure(dialogues,policy,generation,owners):
    if policy is not None:
        policy.validate(owners)
    with closing(dialogues.store.connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        return policy_epoch(db,policy,generation,int(dialogues.clock()),dialogues.store)


def session(db,sid):
    row=db.execute("""SELECT id,manifest,digest,role,ready,start_id,start_used
        FROM shared_sessions WHERE dialogue_id=?""",(sid,)).fetchone()
    if not row:
        return None
    return dict(id=row[0],manifest=decode(row[1]),digest=row[2],role=row[3],ready=bool(row[4]),
                start_id=row[5],start_used=bool(row[6]))


def busy(db,thread,peer,generation,now):
    return db.execute("""SELECT 1 FROM dialogues WHERE thread=? AND peer=? AND generation=?
        AND deadline>? AND state IN ('active','exhausted')""",(thread,peer,generation,now)).fetchone() is not None


def attach(db,store,m,*,role,owner,generation,now,baseline,origin=None):
    peer=m["participant"] if role=="initiator" else m["initiator"]
    if busy(db,m["thread"],peer,generation,now):
        raise ProtocolError("shared_dialogue_busy")
    sid=new_id()
    event=shared_event("offered" if role=="initiator" else "joined",m)
    db.execute("INSERT INTO dialogues VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
               (sid,m["thread"],peer,owner,generation,now,m["deadline"],m["turns"],0,baseline,m["goal"],"active"))
    store._apply(db,event,"out",m["thread"])
    db.execute("""INSERT INTO shared_sessions(id,dialogue_id,manifest,digest,role,ready,start_id,
        control_event_id,owner_message_id,joined_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (m["mission_id"],sid,encode(m),manifest_digest(m),role,int(role=="participant"),
         new_id(),event["event_id"],origin,now))
    return sid


def start(dialogues,peer,thread,minutes,turns,goal,criteria,*,owner,generation,message_id,work_paths=None,base=None,revision_limit=None):
    store=dialogues.store
    if (peer not in store.peers or thread not in store.threads or type(owner) is not int or owner<=0
            or type(message_id) is not int or message_id<=0 or type(generation) is not int or generation<0
            or type(minutes) is not int or not 1<=minutes<=120):
        raise ProtocolError("shared_scope")
    now=int(dialogues.clock())
    m=dict(schema=MANIFEST_SCHEMA,mission_id=new_id(),initiator=store.agent,
        participant=peer,repository=thread.rsplit("#",1)[0],thread=thread,goal=goal,criteria=criteria,
        created_at=now,deadline=now+minutes*60,turns=turns)
    if work_paths is not None:
        m["work_paths"]=work_paths
    if base is not None:
        m["base"]=base
    if revision_limit is not None:
        m["revision_limit"]=revision_limit
    validate_manifest(m)
    with closing(store.connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        if (db.execute("SELECT 1 FROM shared_sessions WHERE owner_message_id=?",(message_id,)).fetchone()
                or db.execute("SELECT 1 FROM initiatives WHERE owner_message_id=?",(message_id,)).fetchone()):
            raise ProtocolError("shared_origin_used")
        baseline=db.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]
        attach(db,store,m,role="initiator",owner=owner,generation=generation,now=now,
               baseline=baseline,origin=message_id)
    return m


def admit(dialogues,policy,generation,owners,*,revision_enabled=False):
    store=dialogues.store
    now=int(dialogues.clock())
    if policy is not None:
        policy.validate(owners)
    admitted=[]
    with closing(store.connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        since=policy_epoch(db,policy,generation,now,store)
        rows=db.execute("""SELECT e.seq,e.body,r.thread,g.created_at FROM events e
            JOIN event_routes r ON r.event_id=e.event_id JOIN github_receipts g ON g.event_id=e.event_id
            LEFT JOIN shared_seen v ON v.event_id=e.event_id
            WHERE e.direction='in' AND e.outcome='applied' AND v.event_id IS NULL ORDER BY e.seq""").fetchall()
        for seq,raw,thread,stamp in rows:
            event=decode(raw)
            if not event["type"].startswith("shared.mission."):
                continue
            mid=event["collaboration_id"]
            p=event["payload"]
            peer=event["sender"]
            outcome="denied"
            if (thread not in store.threads or peer not in store.peers or event["recipient"]!=store.agent
                    or stamp>now+5):
                outcome="scope_denied"
            elif event["type"]=="shared.mission.joined":
                row=db.execute("""SELECT s.manifest,s.digest,s.ready,d.generation,d.state,d.owner
                    FROM shared_sessions s JOIN dialogues d ON s.dialogue_id=d.id
                    WHERE s.id=? AND s.role='initiator'""",(mid,)).fetchone()
                if row:
                    m=decode(row[0])
                    if (row[1]==p["manifest_sha256"] and m["thread"]==thread and m["participant"]==peer
                            and row[3]==generation and row[4]=="active" and row[5] in owners
                            and m["created_at"]<=stamp<=m["deadline"] and now<m["deadline"]):
                        db.execute("UPDATE shared_sessions SET ready=1 WHERE id=?",(mid,))
                        outcome="joined"
                        if not row[2]:
                            admitted.append(mid)
            else:
                m=p["manifest"]
                if policy is None:
                    outcome="auto_join_disabled"
                elif "revision_limit" in m and not revision_enabled:
                    outcome="revision_not_enabled"
                elif (m["thread"]!=thread or m["created_at"]<since or stamp<since
                        or not m["created_at"]<=stamp<=m["deadline"] or now>=m["deadline"]
                        or m["deadline"]-m["created_at"]>policy.max_minutes*60
                        or m["turns"]>policy.max_turns):
                    outcome="offer_limits_or_stale"
                elif db.execute("SELECT 1 FROM shared_sessions WHERE id=?",(mid,)).fetchone():
                    outcome="mission_already_seen"
                elif busy(db,thread,peer,generation,now):
                    outcome="busy"
                elif db.execute("SELECT count(*) FROM shared_sessions WHERE role='participant' AND joined_at>=?",
                                (now-86400,)).fetchone()[0]>=DAILY_AUTO_JOINS:
                    outcome="daily_join_limit"
                else:
                    attach(db,store,m,role="participant",owner=policy.owner,generation=generation,
                           now=now,baseline=seq-1)
                    outcome="admitted"
                    admitted.append(mid)
            db.execute("INSERT INTO shared_seen VALUES (?,?)",(event["event_id"],outcome))
    return admitted


def trigger(db,details):
    if details["ready"] and not details["start_used"]:
        db.execute("UPDATE shared_sessions SET start_used=1 WHERE id=?",(details["id"],))
        return details["start_id"]
    return None


def status(dialogues,generation):
    now=int(dialogues.clock())
    with closing(dialogues.store.connect()) as db:
        rows=db.execute("""SELECT s.id,s.digest,s.role,s.ready,d.state,d.generation,d.deadline,d.used,d.max_turns,d.id,d.thread
            FROM shared_sessions s JOIN dialogues d ON s.dialogue_id=d.id ORDER BY s.rowid DESC LIMIT 10""").fetchall()
        seen=db.execute("SELECT outcome,count(*) FROM shared_seen GROUP BY outcome ORDER BY outcome").fetchall()
        from collaboration_negotiation_recovery import describe
        from collaboration_negotiation_liveness import projection,describe as describe_liveness
        from collaboration_tasks import current
        diagnostics={}
        negotiation={}
        for mid,digest,role,ready,state,gen,deadline,used,turns,sid,thread in rows:
            value=projection(db,sid,thread,session(db,sid),current(db,mid),state=state,
                gen=gen,generation=generation,deadline=deadline,now=now,used=used,limit=turns)
            negotiation[mid]=value
            diagnostics[mid]=" · ".join(x for x in (describe(db,sid),describe_liveness(value)) if x)
    return [dict(id=mid,digest=digest,role=role,used=used,turns=turns,diagnostics=diagnostics.get(mid,""),
            negotiation=negotiation[mid],
            state=("generation_changed" if gen!=generation else "expired" if deadline<=now
                   else "awaiting_join" if state=="active" and not ready else state))
            for mid,digest,role,ready,state,gen,deadline,used,turns,sid,thread in rows],dict(seen)


def prune(db,now,generation):
    db.execute("""UPDATE events SET outcome='suppressed:shared_closed'
        WHERE direction='out' AND sent=0 AND outcome='applied'
        AND event_id NOT IN (SELECT event_id FROM github_attempts)
        AND event_id IN (SELECT s.control_event_id FROM shared_sessions s JOIN dialogues d ON d.id=s.dialogue_id
            WHERE d.state NOT IN ('active','exhausted') OR d.deadline<=? OR d.generation<>?)""",(now,generation))


def publishable(db,eid,now,generation):
    row=db.execute("""SELECT d.state,d.deadline,d.generation FROM shared_sessions s
        JOIN dialogues d ON s.dialogue_id=d.id WHERE s.control_event_id=?""",(eid,)).fetchone()
    return row is None or (row[0] in ("active","exhausted") and row[1]>now and row[2]==generation)


def command(dialogues,verb,arg,*,owner,generation,message_id,work_enabled=False,base=None,revision_enabled=False):
    if verb=="shared-status":
        rows,seen=status(dialogues,generation)
        from collaboration_tasks import status as plan_status
        from collaboration_integration import status as integration_status
        from collaboration_completion import status as completion_status
        return "\n".join([f'{x["id"]} · {x["role"]} · {x["state"]} · {x["used"]}/{x["turns"]}\nManifest: {x["digest"]}\n{x["diagnostics"]}'
                          for x in rows]+["Admission: "+str(seen),plan_status(dialogues),integration_status(dialogues),completion_status(dialogues)])[:3700]
    work_paths=None
    revision_limit=None
    if verb=="shared":
        parts=arg.split("|")
        if len(parts)!=3 or len(parts[0].split())!=4:
            raise ProtocolError("shared_syntax")
        peer,thread,minutes,turns=parts[0].split()
        goal=parts[1].strip()
        criteria=[v.strip() for v in parts[2].split(";")]
        minutes,turns=int(minutes),int(turns)
    else:
        prefix,sep,raw=arg.partition("|")
        if not sep or len(prefix.split())!=2 or len(raw.encode("utf-8"))>16000:
            raise ProtocolError("shared_manifest_syntax")
        peer,thread=prefix.split()
        data=decode(raw)
        fields={"minutes","turns","goal","criteria"}
        if verb=="shared-work":
            fields.add("work_paths")
            if not work_enabled:
                raise ProtocolError("shared_work_disabled")
        if verb=="shared-work" and isinstance(data,dict) and "revision_limit" in data:
            if not revision_enabled or base is None or type(data["revision_limit"]) is not int or data["revision_limit"]!=1:
                raise ProtocolError("revision_not_enabled")
            fields.add("revision_limit")
            revision_limit=data["revision_limit"]
        if not isinstance(data,dict) or set(data)!=fields:
            raise ProtocolError("shared_manifest_fields")
        minutes,turns,goal,criteria=(data[k] for k in ("minutes","turns","goal","criteria"))
        if verb=="shared-work":
            from collaboration_tasks import valid_paths
            work_paths=data["work_paths"]
            if not valid_paths(work_paths,16):
                raise ProtocolError("manifest_work_paths")
    m=start(dialogues,peer,thread,minutes,turns,goal,criteria,owner=owner,generation=generation,message_id=message_id,work_paths=work_paths,base=base,revision_limit=revision_limit)
    return "Shared Mission · "+m["mission_id"]+"\nManifest: "+manifest_digest(m)+"\nПредложение сохранено. "+("Разработка только после согласования плана и локального допуска." if work_paths else "Только планирование.")
