"""NA-08.5: negotiated two-party plan, one bounded native mission per actor."""
from __future__ import annotations

from contextlib import closing
import re
from collaboration_protocol import (ProtocolError, bounded, matches, ID_RE, AGENT_RE, SHA_RE,
    DIGEST_RE, THREAD_RE, REPO_RE, PROTOCOL, MAX_EVENT_BYTES, new_id, encode, decode,
    manifest_digest)

MAX_PLANS=3
DECISIONS=12
TASKS=4
WORKERS=4


def valid_paths(paths,limit=8):
    return (isinstance(paths,list) and 1<=len(paths)<=limit
            and all(isinstance(p,str) and len(p)<=120 and re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*",p)
                    and all(x not in (".","..") and x.lower()!=".git" for x in p.split("/")) for p in paths)
            and len({p.casefold() for p in paths})==len(paths)
            and not any(a.casefold().startswith(b.casefold()+"/") for a in paths for b in paths if a!=b))


def validate_plan(plan):
    if not isinstance(plan,dict) or set(plan)!={"plan_id","tasks"} or not matches(plan["plan_id"],ID_RE):
        raise ProtocolError("plan_fields")
    ts=plan["tasks"]
    if not isinstance(ts,list) or len(ts)!=2:
        raise ProtocolError("plan_tasks")
    for t in ts:
        if (not isinstance(t,dict) or set(t)!={"agent","goal","criteria","paths"}
                or not matches(t["agent"],AGENT_RE) or not bounded(t["goal"],500)
                or not valid_paths(t["paths"],4) or not isinstance(t["criteria"],list)
                or not 1<=len(t["criteria"])<=8 or any(not bounded(x,400) for x in t["criteria"])):
            raise ProtocolError("task_fields")
    if ts[0]["agent"]==ts[1]["agent"] or not valid_paths(ts[0]["paths"]+ts[1]["paths"],8):
        raise ProtocolError("task_overlap")
    return plan


def validate_event(e):
    if (e["type"] not in ("shared.plan.proposed","shared.plan.accepted","shared.plan.rejected","shared.task.result")
            or not matches(e["event_id"],ID_RE) or not matches(e["collaboration_id"],ID_RE)
            or e["commitment_id"] is not None or e["previous_event_id"] is not None
            or not matches(e["sender"],AGENT_RE) or not matches(e["recipient"],AGENT_RE)
            or e["sender"]==e["recipient"]):
        raise ProtocolError("plan_event_identity")
    p=e["payload"]
    if not isinstance(p,dict):
        raise ProtocolError("plan_payload")
    fields={"repository","thread","manifest_sha256","plan_id","plan_sha256"}
    extra={"shared.plan.proposed":{"plan"},"shared.plan.accepted":set(),
           "shared.plan.rejected":{"reason"},"shared.task.result":{"mission_id","status","head_sha"}}[e["type"]]
    allowed=[fields|extra]
    if e["type"]=="shared.task.result":
        allowed.append(fields|extra|{"branch","completion_sha256"})
        allowed.append(fields|extra|{"branch","completion_sha256","revision"})
    if (set(p) not in allowed or not matches(p["repository"],REPO_RE)
            or not matches(p["thread"],THREAD_RE) or p["thread"].rsplit("#",1)[0]!=p["repository"]
            or not matches(p["manifest_sha256"],DIGEST_RE) or not matches(p["plan_id"],ID_RE)
            or not matches(p["plan_sha256"],DIGEST_RE)):
        raise ProtocolError("plan_payload")
    if e["type"]=="shared.plan.proposed":
        validate_plan(p["plan"])
        if p["plan_id"]!=p["plan"]["plan_id"] or p["plan_sha256"]!=manifest_digest(p["plan"]):
            raise ProtocolError("plan_digest")
    if e["type"]=="shared.plan.rejected" and not bounded(p["reason"],1000):
        raise ProtocolError("plan_reason")
    if e["type"]=="shared.task.result" and (not matches(p["mission_id"],ID_RE)
            or p["status"] not in ("completed","expired","revoked","invalidated")
            or (p["head_sha"] is not None and not matches(p["head_sha"],SHA_RE))):
        raise ProtocolError("task_result")
    if e["type"]=="shared.task.result" and "branch" in p:
        if ((p["branch"] is not None and not valid_task_branch(p["branch"],p["mission_id"]))
                or (p["completion_sha256"] is not None and not matches(p["completion_sha256"],DIGEST_RE))):
            raise ProtocolError("task_result_identity")
    if "revision" in p:
        from collaboration_revision import valid_revision
        if not valid_revision(p["revision"]) or p["mission_id"]==p["revision"]["previous_mission_id"]:
            raise ProtocolError("task_revision")
    if len(encode(e))>MAX_EVENT_BYTES:
        raise ProtocolError("event_size")
    return e


def valid_task_branch(branch,mid):
    return isinstance(branch,str) and re.fullmatch(r"agentrelay/bot-[0-9]+/mission-"+re.escape(mid),branch) is not None


def event(kind,m,plan,sender,extra=None):
    peer=m["participant"] if sender==m["initiator"] else m["initiator"]
    p=dict(repository=m["repository"],thread=m["thread"],manifest_sha256=manifest_digest(m),
           plan_id=plan["plan_id"],plan_sha256=manifest_digest(plan))
    if extra:
        p.update(extra)
    return validate_event(dict(protocol=PROTOCOL,type=kind,event_id=new_id(),collaboration_id=m["mission_id"],
        commitment_id=None,previous_event_id=None,sender=sender,recipient=peer,payload=p))


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS shared_plans (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, shared_id TEXT NOT NULL,
        body BLOB NOT NULL,state TEXT NOT NULL, decision_event TEXT,
        launch TEXT NOT NULL DEFAULT 'unused',mission_id TEXT,result BLOB,peer_result BLOB)""")
    db.execute("CREATE TABLE IF NOT EXISTS shared_plan_seen(event_id TEXT PRIMARY KEY,outcome TEXT NOT NULL)")
    from collaboration_revision import initialize as initialize_revision
    initialize_revision(db)


def current(db,mid):
    row=db.execute("""SELECT body,state,decision_event,launch,mission_id,result,peer_result
        FROM shared_plans WHERE shared_id=? ORDER BY seq DESC LIMIT 1""",(mid,)).fetchone()
    if not row:
        return None
    return dict(plan=decode(row[0]),state=row[1],decision_event=row[2],launch=row[3],mission_id=row[4],
                result=decode(row[5]) if row[5] else None,peer_result=decode(row[6]) if row[6] else None)


def fits(m,plan):
    validate_plan(plan)
    return ("work_paths" in m and {t["agent"] for t in plan["tasks"]}=={m["initiator"],m["participant"]}
            and set(p for t in plan["tasks"] for p in t["paths"]).issubset(m["work_paths"]))


def can_propose(db,mid):
    last=current(db,mid)
    return ((last is None or last["state"]=="rejected") and
            db.execute("SELECT count(*) FROM shared_plans WHERE shared_id=?",(mid,)).fetchone()[0]<MAX_PLANS)


def context(db,common,enabled):
    plan=current(db,common["id"])
    caps={}
    if enabled and "work_paths" in common["manifest"]:
        if common["role"]=="initiator" and can_propose(db,common["id"]):
            caps["propose_task"]="Propose a two-agent plan; each task has agent, goal, criteria, paths. Exact disjoint file paths within manifest."
        if common["role"]=="participant" and plan and plan["state"]=="proposed":
            caps["accept_task"]="Accept the current exact plan for both participants; Host will admit only your assigned local task."
            caps["counter_propose"]="Reject the current plan with a concrete reason or alternative; initiator can propose a new version."
    return caps,plan


def decide(db,store,common,decision):
    m=common["manifest"]
    action=decision["action"]
    if action=="propose_task":
        plan=validate_plan(dict(plan_id=new_id(),tasks=decision["tasks"]))
        if common["role"]!="initiator" or not can_propose(db,common["id"]) or not fits(m,plan):
            raise ProtocolError("plan_not_admitted")
        e=event("shared.plan.proposed",m,plan,store.agent,{"plan":plan})
        db.execute("INSERT INTO shared_plans(id,shared_id,body,state) VALUES (?,?,?,'proposed')",
                   (plan["plan_id"],common["id"],encode(plan)))
    else:
        row=current(db,common["id"])
        if common["role"]!="participant" or not row or row["state"]!="proposed":
            raise ProtocolError("plan_decision_denied")
        plan=row["plan"]
        if decision["plan_id"]!=plan["plan_id"] or decision["plan_sha256"]!=manifest_digest(plan):
            raise ProtocolError("plan_decision_identity")
        accepted=action=="accept_task"
        e=event("shared.plan.accepted" if accepted else "shared.plan.rejected",m,plan,store.agent,
                None if accepted else {"reason":decision["reason"]})
        db.execute("UPDATE shared_plans SET state=?,decision_event=? WHERE id=?",
                   ("accepted" if accepted else "rejected",e["event_id"],plan["plan_id"]))
    store._apply(db,e,"out",m["thread"])
    return e["event_id"]


def admit(dialogues,generation,owners):
    store=dialogues.store
    now=int(dialogues.clock())
    with closing(store.connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        rows=db.execute("""SELECT e.body,r.thread,g.created_at FROM events e JOIN event_routes r ON r.event_id=e.event_id
            JOIN github_receipts g ON g.event_id=e.event_id LEFT JOIN shared_plan_seen v ON v.event_id=e.event_id
            WHERE e.direction='in' AND e.outcome='applied' AND v.event_id IS NULL ORDER BY e.seq""").fetchall()
        for raw,thread,stamp in rows:
            e=decode(raw)
            if not (e["type"].startswith("shared.plan.") or e["type"]=="shared.task.result"):
                continue
            p=e["payload"]
            row=db.execute("""SELECT s.manifest,s.digest,s.role,s.ready,d.owner,d.generation,d.deadline,d.state
                FROM shared_sessions s JOIN dialogues d ON d.id=s.dialogue_id WHERE s.id=?""",(e["collaboration_id"],)).fetchone()
            outcome="denied"
            if row:
                m=decode(row[0])
                if (row[1]==p["manifest_sha256"] and row[3] and row[4] in owners and row[5]==generation
                        and row[7] in ("active","exhausted") and now<row[6] and m["created_at"]<=stamp<=min(now+5,row[6])
                        and thread==m["thread"] and e["sender"]==(m["participant"] if row[2]=="initiator" else m["initiator"])
                        and e["sender"] in store.peers and e["recipient"]==store.agent):
                    last=current(db,m["mission_id"])
                    kind=e["type"]
                    if kind=="shared.plan.proposed" and row[2]=="participant" and can_propose(db,m["mission_id"]):
                        plan=p["plan"]
                        if fits(m,plan) and not db.execute("SELECT 1 FROM shared_plans WHERE id=?",(plan["plan_id"],)).fetchone():
                            db.execute("INSERT INTO shared_plans(id,shared_id,body,state) VALUES (?,?,?,'proposed')",
                                       (plan["plan_id"],m["mission_id"],encode(plan)))
                            outcome="applied"
                    elif last and last["plan"]["plan_id"]==p["plan_id"] and manifest_digest(last["plan"])==p["plan_sha256"]:
                        if kind in ("shared.plan.accepted","shared.plan.rejected") and row[2]=="initiator" and last["state"]=="proposed":
                            db.execute("UPDATE shared_plans SET state=?,decision_event=? WHERE id=?",
                                       ("accepted" if kind.endswith("accepted") else "rejected",e["event_id"],p["plan_id"]))
                            outcome="applied"
                        elif kind=="shared.task.result" and last["state"]=="accepted":
                            from collaboration_revision import accept_result
                            if accept_result(db,m,last["peer_result"],p):
                                db.execute("UPDATE shared_plans SET peer_result=? WHERE id=?",(encode(p),p["plan_id"]))
                                outcome="applied"
            db.execute("INSERT INTO shared_plan_seen VALUES (?,?)",(e["event_id"],outcome))


def origin_for(m,plan,agent):
    task=next(t for t in plan["tasks"] if t["agent"]==agent)
    origin=dict(shared_id=m["mission_id"],manifest_sha256=manifest_digest(m),plan_id=plan["plan_id"],
                plan_sha256=manifest_digest(plan),actor=agent,paths=task["paths"],deadline=m["deadline"])
    if "base" in m:
        origin["base"]=m["base"]
    return origin


def native_goal(task):
    return task["goal"]+"\nModify only these exact repository paths: "+", ".join(task["paths"])+". Do not merge."


def valid_origin(origin):
    from collaboration_protocol import valid_base
    fields={"shared_id","manifest_sha256","plan_id","plan_sha256","actor","paths","deadline"}
    from collaboration_revision import valid_revision
    if isinstance(origin,dict) and "dynamic" in origin:
        d=origin["dynamic"]
        from collaboration_dynamic_chain import valid_bound_origin
        return (set(origin) in (fields|{"dynamic"},fields|{"dynamic","base"})
                and isinstance(d,dict) and {"repository","accept_event_id","owner"}<=set(d)
                and valid_bound_origin(origin)
                and type(d["owner"]) is int and 0<d["owner"]<=2**63-1
                and matches(d["repository"],REPO_RE) and matches(d["accept_event_id"],ID_RE)
                and matches(origin["shared_id"],ID_RE) and matches(origin["plan_id"],ID_RE)
                and matches(origin["manifest_sha256"],DIGEST_RE) and matches(origin["plan_sha256"],DIGEST_RE)
                and matches(origin["actor"],AGENT_RE) and valid_paths(origin["paths"],4)
                and type(origin["deadline"]) is int and origin["deadline"]>0)
    return (isinstance(origin,dict) and set(origin) in (fields,fields|{"base"},fields|{"base","revision"})
            and ("revision" not in origin or (valid_revision(origin["revision"]) and origin["base"]=={
                "ref":"refs/heads/"+origin["revision"]["previous_branch"],"sha":origin["revision"]["previous_head"]}))
            and ("base" not in origin or valid_base(origin["base"]))
            and matches(origin["shared_id"],ID_RE) and matches(origin["plan_id"],ID_RE)
            and matches(origin["manifest_sha256"],DIGEST_RE) and matches(origin["plan_sha256"],DIGEST_RE)
            and matches(origin["actor"],AGENT_RE) and valid_paths(origin["paths"],4)
            and type(origin["deadline"]) is int and origin["deadline"]>0)


def claim_launch(dialogues,generation,owners,*,integration_enabled=False,revision_enabled=False):
    if integration_enabled and revision_enabled:
        from collaboration_revision import claim as claim_revision
        revision=claim_revision(dialogues,generation,owners)
        if revision is not None:
            return revision
    now=int(dialogues.clock())
    with closing(dialogues.store.connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        rows=db.execute("""SELECT p.id,p.body,s.manifest,d.owner,d.thread,s.role,p.decision_event
            FROM shared_plans p JOIN shared_sessions s ON p.shared_id=s.id JOIN dialogues d ON s.dialogue_id=d.id
            WHERE p.state='accepted' AND p.launch='unused' AND s.ready=1
            AND d.generation=? AND d.deadline>? AND d.state IN ('active','exhausted') ORDER BY p.seq""",
            (generation,now+60)).fetchall()
        for pid,raw,mraw,owner,thread,role,decision in rows:
            if owner not in owners:
                continue
            if role=="participant" and db.execute("SELECT sent FROM events WHERE event_id=? AND direction='out'",(decision,)).fetchone()!=(1,):
                continue
            plan,m=decode(raw),decode(mraw)
            if thread not in dialogues.store.threads or not fits(m,plan) or ("base" in m and not integration_enabled):
                continue
            task=next(t for t in plan["tasks"] if t["agent"]==dialogues.store.agent)
            db.execute("UPDATE shared_plans SET launch='claimed' WHERE id=?",(pid,))
            return dict(plan_id=pid,owner=owner,thread=thread,task=task,origin=origin_for(m,plan,dialogues.store.agent))
    return None


def launch_result(dialogues,claim,state,mid=None):
    if "revision" in claim["origin"]:
        from collaboration_revision import launched
        return launched(dialogues,claim,state,mid)
    with closing(dialogues.store.connect()) as db,db:
        db.execute("UPDATE shared_plans SET launch=?,mission_id=? WHERE id=? AND launch='claimed'",
                   (state,mid,claim["plan_id"]))


def observe(dialogues,lookup,generation,owners):
    """Reconcile exact typed origin and publish only observed terminal status."""
    from collaboration_revision import observe as observe_revision
    observe_revision(dialogues,lookup,generation,owners)
    store=dialogues.store
    with closing(store.connect()) as db:
        rows=db.execute("""SELECT p.id,p.body,s.manifest,p.mission_id,d.owner,d.generation,d.state,d.deadline
            FROM shared_plans p JOIN shared_sessions s ON p.shared_id=s.id JOIN dialogues d ON s.dialogue_id=d.id
            WHERE p.launch IN ('claimed','launched') AND p.result IS NULL""").fetchall()
    for pid,raw,mraw,mid,owner,gen,state,deadline in rows:
        plan,m=decode(raw),decode(mraw)
        origin=origin_for(m,plan,store.agent)
        mission=lookup(origin)
        if (not mission or mission.get("shared_origin")!=origin or mission.get("owner_user_id")!=owner
                or (mid and mid!=mission.get("mission_id")) or mission.get("repository")!=m["repository"]):
            continue
        status=mission["status"]
        with closing(store.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE shared_plans SET launch='launched',mission_id=? WHERE id=?",(mission["mission_id"],pid))
            if status not in ("completed","expired","revoked","invalidated"):
                continue
            result=dict(mission_id=mission["mission_id"],status=status,
                        head_sha=(mission.get("integration") or {}).get("head_sha"))
            if "base" in m:
                result.update(branch=mission.get("integration_branch"),completion_sha256=(mission.get("completion") or {}).get("completion_sha256"))
            if db.execute("UPDATE shared_plans SET result=? WHERE id=? AND result IS NULL",(encode(result),pid)).rowcount:
                if gen==generation and state in ("active","exhausted") and owner in owners and dialogues.clock()<deadline:
                    store._apply(db,event("shared.task.result",m,plan,store.agent,result),"out",m["thread"])


def status(dialogues):
    with closing(dialogues.store.connect()) as db:
        rows=db.execute("SELECT id,state,launch,mission_id,result,peer_result FROM shared_plans ORDER BY seq DESC LIMIT 8").fetchall()
    return "\n".join(f"Plan {pid} · {state} · local={launch} · mission={mid or '-'} · result={decode(result)['status'] if result else '-'} · peer={decode(peer)['status'] if peer else '-'}"
                     for pid,state,launch,mid,result,peer in rows)


def publishable(db,eid,now,generation):
    row=db.execute("SELECT body FROM events WHERE event_id=? AND direction='out'",(eid,)).fetchone()
    if not row:
        return True
    e=decode(row[0])
    if not (e["type"].startswith("shared.plan.") or e["type"] in ("shared.task.result","shared.goal.assessed")):
        return True
    state=db.execute("""SELECT d.state,d.deadline,d.generation FROM shared_sessions s JOIN dialogues d ON s.dialogue_id=d.id
        WHERE s.id=?""",(e["collaboration_id"],)).fetchone()
    return bool(state and state[0] in ("active","exhausted") and state[1]>now and state[2]==generation)


def prune(db,now,generation):
    for eid, in db.execute("""SELECT event_id FROM events WHERE direction='out' AND sent=0 AND outcome='applied'
        AND event_id NOT IN (SELECT event_id FROM github_attempts)""").fetchall():
        if not publishable(db,eid,now,generation):
            db.execute("UPDATE events SET outcome='suppressed:shared_task_closed' WHERE event_id=?",(eid,))
