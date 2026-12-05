"""NA-09.7c2: mapped execution via the existing Dynamic Native lane only."""
from contextlib import closing
import json
from collaboration_protocol import decode,manifest_digest
from project_kernel import ident,require,canonical
from project_commitment_mapping import context,snapshot
from project_mission_fence import exists,paused

FRESH_SECONDS=180


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS project_commitment_execution(
        objective_id TEXT PRIMARY KEY REFERENCES project_commitment_mappings(objective_id),
        body TEXT NOT NULL,created_at INTEGER NOT NULL)""")


def _find(db,origin):
    if not exists(db,"project_commitment_mappings"):
        return None
    row=db.execute("""SELECT objective_id FROM project_commitment_mappings
        WHERE dynamic_objective_id=? AND commitment_id=?""",
        (origin["shared_id"],origin["plan_id"])).fetchone()
    return context(db,row[0]) if row else None


def _identity(v,origin):
    offer=v["offer"]
    d=origin["dynamic"]
    return (origin["shared_id"]==v["dynamic"]["id"] and origin["manifest_sha256"]==v["dynamic_sha256"]
        and origin["plan_id"]==v["commitment_id"] and origin["plan_sha256"]==manifest_digest(offer)
        and origin["paths"]==offer["paths"] and origin["deadline"]==offer["deadline"]
        and origin["actor"]==offer["performer"] and d["repository"]==v["dynamic"]["repository"]
        and d["accept_event_id"]==v["accept_receipt"]["event"]["event_id"] and d["owner"]==v["owner"])


def _direction_live(db,direction,v,policy,now):
    if direction is None or not direction.transport_connected or not policy.execution_enabled:
        return False
    if v["owner"] not in policy.owners or v["generation"]!=policy.generation:
        return False
    base,_,_=direction._read(db,v["project_id"],v["owner"],policy,writable=True)
    _,active=direction._heads(db,base)
    scan=db.execute("SELECT attempted_at,state FROM project_direction_scans WHERE direction_id=?",
        (base["id"],)).fetchone()
    p=direction.kernel.project(db,v["project_id"],v["owner"],policy,writable=True)
    return bool(active and manifest_digest(active)==v["direction_sha256"]
        and scan and scan[1]=="observed" and 0<=now-scan[0]<=FRESH_SECONDS
        and now<min(v["offer"]["deadline"],v["local_dynamic_deadline"])
        and not paused(db,v["owner"],policy.chat_id,p["alias"],p["repository"]))


def arm(direction,oid,accept_id,*,owner,policy,message_id):
    oid,accept_id=ident(oid),ident(accept_id)
    def apply(db,now):
        v=context(db,oid)
        require(v is not None and v["owner"]==owner and v["offer"]["mode"]=="development"
            and accept_id==v["accept_receipt"]["event"]["event_id"],"commitment_execution_identity")
        require(_direction_live(db,direction,v,policy,now),"commitment_execution_direction")
        require(not db.execute("SELECT 1 FROM project_commitment_execution WHERE objective_id=?",(oid,)).fetchone(),
            "commitment_execution_already_armed")
        fresh=snapshot(direction,v["direction"],v["dynamic"]["id"],v["dynamic_sha256"],
            v["commitment_id"],accept_id,owner,policy,now)
        require(all(fresh[k]==v[k] for k in ("dynamic","offer","offer_receipt","accept_receipt","dependencies",
            "local_dynamic_deadline")),"commitment_execution_snapshot_changed")
        with closing(direction.store.connect()) as other:
            require(exists(other,"dynamic_launches") and exists(other,"dynamic_work_grants"),
                "commitment_execution_native_disabled")
            require(not other.execute("SELECT 1 FROM dynamic_launches WHERE objective_id=? AND commitment_id=?",
                (v["dynamic"]["id"],v["commitment_id"])).fetchone(),"commitment_execution_launch_exists")
        g=dict(objective_id=oid,accept_event_id=accept_id,owner=owner,chat=policy.chat_id,
            generation=policy.generation,direction_sha256=v["direction_sha256"],dynamic_sha256=v["dynamic_sha256"],
            commitment_id=v["commitment_id"],created_at=now,expires_at=min(v["offer"]["deadline"],
                v["local_dynamic_deadline"]),source_message_id=message_id)
        db.execute("INSERT INTO project_commitment_execution VALUES (?,?,?)",(oid,canonical(g),now))
        return oid
    return direction.kernel.change(owner,policy,message_id,"project_commitment_execution_armed",
        dict(objective_id=oid,accept_event_id=accept_id),apply)


def allowed_in_transaction(db,direction,origin,policy,now):
    """Project-side consent only; no dynamic DB or network I/O.

    The caller owns the EventJournal transaction and identity check.
    Used by Gateway inside its durable operation admission.
    """
    try:
        from project_distributed_activity import permits
        if not permits(db,origin,policy,now):
            return False
        v=_find(db,origin)
        if v is None:
            return True
        if not _identity(v,origin) or not exists(db,"project_commitment_execution"):
            return False
        r=db.execute("SELECT body FROM project_commitment_execution WHERE objective_id=?",(v["objective_id"],)).fetchone()
        if r is None:
            return False
        g=json.loads(r[0])
        return (g["objective_id"]==v["objective_id"] and g["owner"]==v["owner"]
            and g["generation"]==policy.generation and g["chat"]==policy.chat_id
            and g["direction_sha256"]==v["direction_sha256"] and g["dynamic_sha256"]==v["dynamic_sha256"]
            and g["commitment_id"]==v["commitment_id"]
            and g["accept_event_id"]==origin["dynamic"]["accept_event_id"]
            and g["created_at"]<=now<g["expires_at"]
            and _direction_live(db,direction,v,policy,now))
    except (ValueError,TypeError,KeyError):
        return False


def allowed(host,origin,policy):
    """Extra gate, including when Shared Direction is disabled."""
    missions=getattr(host,"missions",None)
    if missions is None:
        return False
    direction=getattr(host,"project_shared_direction",None)
    with closing(missions.journal._connect()) as db:
        db.row_factory=None
        db.execute("BEGIN")
        missions.journal._check_identity(db)
        return allowed_in_transaction(db,direction,origin,policy,int(missions.clock()))


def reconcile(host,bridge):
    """Recover exact historical links, never accept graph tasks or launch."""
    direction=getattr(host,"project_shared_direction",None)
    missions=getattr(host,"missions",None)
    if direction is None or missions is None:
        return
    with closing(bridge.store.connect()) as db:
        rows=db.execute("""SELECT origin,mission_id FROM dynamic_launches
            WHERE state IN ('claimed','launched','observed')""").fetchall()
    for raw,mid in rows:
        origin=decode(raw)
        m=missions.by_shared_origin(origin)
        if not m or (mid and m["mission_id"]!=mid):
            continue
        with direction.kernel.transaction(write=True) as db:
            v=_find(db,origin)
            if v is None or not _identity(v,origin):
                continue
            if not db.execute("SELECT 1 FROM project_commitment_execution WHERE objective_id=?",
                (v["objective_id"],)).fetchone():
                continue
            offer=v["offer"]
            if not (m.get("shared_origin")==origin and m["owner_user_id"]==v["owner"]
                    and m["repository"]==v["dynamic"]["repository"] and m["generation"]==v["generation"]
                    and m["agent_id"]==direction.kernel.journal.agent_id
                    and m["criteria"]==offer["criteria"]
                    and m["goal"]==offer["goal"]+"\nModify only these exact paths: "+", ".join(offer["paths"])+". Do not merge."):
                continue
            prior=db.execute("SELECT objective_id FROM project_mission_links WHERE mission_id=?",(m["mission_id"],)).fetchone()
            require(prior is None or prior==(v["objective_id"],),"commitment_execution_link_conflict")
            if prior is None:
                db.execute("INSERT INTO project_mission_links VALUES (?,?,?)",
                    (m["mission_id"],v["objective_id"],int(direction.kernel.clock())))


def command(direction,verb,arg,*,owner,policy,message_id):
    words=arg.split()
    if verb=="direction-execute":
        require(len(words)==2,"commitment_execution_syntax")
        oid=arm(direction,*words,owner=owner,policy=policy,message_id=message_id)
        return "Mapped commitment execution consent recorded · "+oid+" · separate Dynamic Native grant required; no launch observed"
    require(verb=="direction-execution" and len(words)==1,"commitment_execution_syntax")
    oid=ident(words[0])
    with direction.kernel.transaction() as db:
        v=context(db,oid)
        require(v is not None,"commitment_mapping_not_found")
        direction._read(db,v["project_id"],owner,policy)
        r=db.execute("SELECT body FROM project_commitment_execution WHERE objective_id=?",(oid,)).fetchone()
        links=db.execute("""SELECT l.mission_id,m.status,m.end_reason FROM project_mission_links l
            JOIN missions m ON m.mission_id=l.mission_id WHERE l.objective_id=? ORDER BY l.linked_at""",(oid,)).fetchall()
        return "\n".join(["Mapped commitment execution · "+oid,
            "Consent: "+("recorded" if r else "absent"),"Native lane only · no graph task execution authority"]+
            [mid+" · "+state+" · "+(why or "-") for mid,state,why in links])
