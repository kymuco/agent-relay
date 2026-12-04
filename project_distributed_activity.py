"""NA-09.7d1: owner-scoped automatic admission of observed commitments.

One immutable direction/dynamic-objective binding. A binding is a permanent
fence, even after expiry/revocation. It never creates a Dynamic Native grant,
accepts a peer offer, calls a model or dispatches a worker.
"""
from contextlib import closing
import json
import uuid

from collaboration_commitments import objective
from collaboration_protocol import decode,manifest_digest,matches,DIGEST_RE
from project_kernel import canonical,ident,require
from project_commitment_mapping import snapshot,insert_mapping
from project_mission_fence import exists,paused


ACTIVITY_AUTHORITY_SCHEMA="project.distributed_activity_authority.v1"


def activity_authority(g):
    return dict(schema=ACTIVITY_AUTHORITY_SCHEMA,effect="project.admit_observed_development",
        dynamic_sha256=g["dynamic_sha256"],direction_sha256=g["direction_sha256"],
        max_admissions=g["limit"],native_grant_required=True,execution_authorized=False)


def valid_activity_authority(g):
    return (type(g.get("limit")) is int and 1<=g["limit"]<=4
        and ("activity_authority" not in g
            or canonical(g["activity_authority"])==canonical(activity_authority(g))))


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS project_activity_grants(
        dynamic_id TEXT PRIMARY KEY,grant_id TEXT UNIQUE NOT NULL,
        project_id TEXT NOT NULL REFERENCES persistent_projects(id),
        owner INTEGER NOT NULL,chat INTEGER NOT NULL,generation INTEGER NOT NULL,
        expires_at INTEGER NOT NULL,revoked INTEGER NOT NULL DEFAULT 0,body TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS project_activity_admissions(
        dynamic_id TEXT NOT NULL REFERENCES project_activity_grants(dynamic_id),
        commitment_id TEXT NOT NULL,objective_id TEXT UNIQUE NOT NULL
            REFERENCES project_commitment_mappings(objective_id),
        accept_event_id TEXT NOT NULL,created_at INTEGER NOT NULL,
        PRIMARY KEY(dynamic_id,commitment_id))""")


def binding(db,dynamic_id):
    if not exists(db,"project_activity_grants"):
        return None
    row=db.execute("""SELECT grant_id,project_id,owner,chat,generation,expires_at,revoked,body
        FROM project_activity_grants WHERE dynamic_id=?""",(dynamic_id,)).fetchone()
    if row is None:
        return None
    g=json.loads(row[7])
    require((g["grant_id"],g["project_id"],g["owner"],g["chat"],g["generation"],g["expires_at"])
        ==row[:6] and g["dynamic_id"]==dynamic_id,"activity_grant_identity")
    return dict(g,revoked=bool(row[6]))


def _current(direction,db,pid,sha,owner,policy,now):
    require(direction.transport_connected and policy.execution_enabled,"activity_disabled")
    base,_,_=direction._read(db,pid,owner,policy,writable=True)
    _,active=direction._heads(db,base)
    scan=db.execute("SELECT attempted_at,state FROM project_direction_scans WHERE direction_id=?",
        (base["id"],)).fetchone()
    p=direction.kernel.project(db,pid,owner,policy,writable=True)
    require(active is not None and manifest_digest(active)==sha and scan and scan[1]=="observed"
        and 0<=now-scan[0]<=180 and not paused(db,owner,policy.chat_id,p["alias"],p["repository"]),
        "activity_direction_not_current")
    direction._route(active)
    return active


def grant(direction,pid,direction_sha,dynamic_id,dynamic_sha,minutes,count,*,owner,policy,message_id):
    pid,dynamic_id=map(ident,(pid,dynamic_id))
    require(matches(direction_sha,DIGEST_RE) and matches(dynamic_sha,DIGEST_RE)
        and type(minutes) is int and 1<=minutes<=60 and type(count) is int and 1<=count<=4,
        "activity_limits")
    def apply(db,now):
        active=_current(direction,db,pid,direction_sha,owner,policy,now)
        require(binding(db,dynamic_id) is None,"activity_already_bound")
        require(not db.execute("SELECT 1 FROM project_commitment_mappings WHERE dynamic_objective_id=?",
            (dynamic_id,)).fetchone(),"activity_existing_mapping")
        with closing(direction.store.connect()) as other:
            other.execute("BEGIN")
            require(all(exists(other,t) for t in ("dynamic_launches","dynamic_work_grants",
                "dynamic_objectives","dynamic_negotiation")),"activity_native_unavailable")
            row=other.execute("""SELECT o.body,o.owner,o.generation,o.deadline,o.closed,n.routes
                FROM dynamic_objectives o JOIN dynamic_negotiation n ON n.objective_id=o.id
                WHERE o.id=?""",(dynamic_id,)).fetchone()
            require(row and row[1]==owner and row[2]==policy.generation and not row[4],
                "activity_dynamic_scope")
            m=objective(decode(row[0]))
            routes=decode(row[5])
            require(m["id"]==dynamic_id and manifest_digest(m)==dynamic_sha
                and m["repository"]==active["repository"] and m["repository_id"]==active["repository_id"]
                and set(m["participants"])==set(active["participants"]) and bool(m["paths"])
                and m["created_at"]<=now<row[3]<=m["deadline"]
                and isinstance(routes,list) and bool(routes) and active["number"] not in routes,
                "activity_dynamic_identity")
            require(not other.execute("SELECT 1 FROM dynamic_launches WHERE objective_id=?",
                (dynamic_id,)).fetchone(),"activity_existing_launch")
        gid=uuid.uuid4().hex
        expires=min(now+minutes*60,row[3])
        g=dict(grant_id=gid,project_id=pid,direction_sha256=direction_sha,dynamic_id=dynamic_id,
            dynamic_sha256=dynamic_sha,owner=owner,chat=policy.chat_id,generation=policy.generation,
            created_at=now,expires_at=expires,limit=count,source_message_id=message_id)
        g["activity_authority"]=activity_authority(g)
        db.execute("INSERT INTO project_activity_grants VALUES (?,?,?,?,?,?,?,0,?)",
            (dynamic_id,gid,pid,owner,policy.chat_id,policy.generation,expires,canonical(g)))
        return gid
    return direction.kernel.change(owner,policy,message_id,"project_activity_granted",
        dict(project_id=pid,direction_sha256=direction_sha,dynamic_id=dynamic_id,
            dynamic_sha256=dynamic_sha,minutes=minutes,count=count),apply)


def _live(g,policy,now):
    return bool(g and valid_activity_authority(g) and not g["revoked"] and policy.execution_enabled and g["owner"] in policy.owners
        and g["chat"]==policy.chat_id and g["generation"]==policy.generation
        and g["created_at"]<=now<g["expires_at"])


def permits(db,origin,policy,now):
    """Read-only, no dynamic DB access: safe inside DynamicNative.claim."""
    g=binding(db,origin["shared_id"])
    if g is None:
        return True
    if not (_live(g,policy,now) and origin["manifest_sha256"]==g["dynamic_sha256"]
            and origin["dynamic"]["owner"]==g["owner"] and origin["deadline"]<=g["expires_at"]):
        return False
    used=db.execute("SELECT count(*) FROM project_activity_admissions WHERE dynamic_id=?",
        (g["dynamic_id"],)).fetchone()[0]
    if used>g["limit"]:
        return False
    row=db.execute("""SELECT a.accept_event_id,m.body,e.body FROM project_activity_admissions a
        JOIN project_commitment_mappings m ON m.objective_id=a.objective_id
        JOIN project_commitment_execution e ON e.objective_id=a.objective_id
        WHERE a.dynamic_id=? AND a.commitment_id=?""",(g["dynamic_id"],origin["plan_id"])).fetchone()
    if not row:
        return False
    v,e=json.loads(row[1]),json.loads(row[2])
    return (row[0]==origin["dynamic"]["accept_event_id"] and v["project_id"]==g["project_id"]
        and v["direction_sha256"]==g["direction_sha256"] and e.get("activity_grant_id")==g["grant_id"])


def negotiation_context(journal,direction,scope,policy,now):
    """Project-side read projection only; safe while dynamic DB is locked.

    No local intents, grant IDs, private project data or new authority in
    the model context. A historical binding remains a fence when disabled.
    """
    if journal is None:
        return None
    m=scope["manifest"]
    with closing(journal._connect()) as db:
        db.row_factory=None
        db.execute("BEGIN")
        journal._check_identity(db)
        g=binding(db,m["id"])
        if g is None:
            return None
        value=dict(direction_sha256=g["direction_sha256"],dynamic_sha256=g["dynamic_sha256"],
            deadline=min(g["expires_at"],scope["deadline"]),remaining_admissions=0,
            state="blocked",direction=None,criteria=[],execution_authorized=False)
        if (direction is None or not direction.transport_connected or not _live(g,policy,now)
                or g["owner"]!=scope["owner"] or manifest_digest(m)!=g["dynamic_sha256"]):
            return value
        try:
            base,_,_=direction._read(db,g["project_id"],g["owner"],policy,writable=True)
            _,active=direction._heads(db,base)
            scan=db.execute("SELECT attempted_at,state FROM project_direction_scans WHERE direction_id=?",
                (base["id"],)).fetchone()
            p=direction.kernel.project(db,g["project_id"],g["owner"],policy,writable=True)
            if (active is None or manifest_digest(active)!=g["direction_sha256"]
                    or not scan or scan[1]!="observed" or not 0<=now-scan[0]<=180
                    or paused(db,g["owner"],policy.chat_id,p["alias"],p["repository"])):
                return value
        except (ValueError,TypeError,KeyError):
            return value
        used=db.execute("SELECT count(*) FROM project_activity_admissions WHERE dynamic_id=?",
            (m["id"],)).fetchone()[0]
        if used>g["limit"]:
            return value
        return dict(value,state="current",direction=active["direction"],criteria=active["criteria"],
            remaining_admissions=max(0,g["limit"]-used))


def _advance_one(direction,bridge,policy,dynamic_id):
    with direction.kernel.transaction(write=True) as db:
        now=int(direction.kernel.clock())
        g=binding(db,dynamic_id)
        if not _live(g,policy,now):
            return None
        if db.execute("SELECT count(*) FROM project_activity_admissions WHERE dynamic_id=?",
                (dynamic_id,)).fetchone()[0]>=g["limit"]:
            return None
        active=_current(direction,db,g["project_id"],g["direction_sha256"],g["owner"],policy,now)
        # Read only. Native remains responsible for claim, route/dependency
        # validation and the separate launch budget.
        with closing(bridge.store.connect()) as other:
            other.execute("BEGIN")
            scope=bridge.neg._scope(other,dynamic_id,policy.generation,{g["owner"]})
            if not scope or manifest_digest(scope["manifest"])!=g["dynamic_sha256"]:
                return None
            limit=bridge.grant_limit(other,scope,policy.generation)
            if limit is None:
                return None
            launched={r[0] for r in other.execute(
                "SELECT commitment_id FROM dynamic_launches WHERE objective_id=?",(dynamic_id,))}
            if len(launched)>=limit:
                return None
            graph=bridge.neg.ledger._graph(other,dynamic_id)
            candidates=[]
            for cid,c in sorted(graph.items()):
                if cid in launched or c["proposer"]==bridge.store.agent:
                    continue
                if db.execute("""SELECT 1 FROM project_commitment_mappings
                    WHERE dynamic_objective_id=? AND commitment_id=?""",(dynamic_id,cid)).fetchone():
                    continue
                if not now+180<=c["offer"]["deadline"]<=g["expires_at"] or not bridge._eligible(other,scope,c,graph):
                    continue
                receipt=other.execute("SELECT number FROM dynamic_receipts WHERE event_id=?",
                    (c["last_event_id"],)).fetchone()
                route=other.execute("""SELECT observed_at,body FROM dynamic_route_context
                    WHERE repository_id=? AND number=?""",(active["repository_id"],receipt[0])).fetchone() if receipt else None
                if route and 0<=now-route[0]<=120 and decode(route[1])["usable"]:
                    candidates.append((cid,c["last_event_id"]))
        for cid,accepted in candidates:
            try:
                snap=snapshot(direction,active,dynamic_id,g["dynamic_sha256"],cid,accepted,g["owner"],policy,now)
            except ValueError:
                continue
            if snap["offer"]["mode"]!="development" or not now+180<=snap["offer"]["deadline"]<=g["expires_at"]:
                continue
            oid=insert_mapping(db,direction,g["project_id"],active,snap,g["owner"],policy,now,
                g["source_message_id"],"owner_activity_grant")
            consent=dict(objective_id=oid,accept_event_id=accepted,owner=g["owner"],chat=g["chat"],
                generation=g["generation"],direction_sha256=g["direction_sha256"],dynamic_sha256=g["dynamic_sha256"],
                commitment_id=cid,created_at=now,expires_at=min(g["expires_at"],snap["offer"]["deadline"],
                    snap["local_dynamic_deadline"]),source_message_id=g["source_message_id"],activity_grant_id=g["grant_id"])
            db.execute("INSERT INTO project_commitment_execution VALUES (?,?,?)",(oid,canonical(consent),now))
            db.execute("INSERT INTO project_activity_admissions VALUES (?,?,?,?,?)",(dynamic_id,cid,oid,accepted,now))
            return oid
    return None


def advance(direction,bridge,policy):
    """At most one new mapping/consent per idle native tick; no external effect."""
    now=int(direction.kernel.clock())
    with direction.kernel.transaction() as db:
        ids=[r[0] for r in db.execute("""SELECT dynamic_id FROM project_activity_grants
            WHERE revoked=0 AND expires_at>? AND generation=? AND chat=? ORDER BY rowid""",
            (now,policy.generation,policy.chat_id))]
    for dynamic_id in ids:
        try:
            oid=_advance_one(direction,bridge,policy,dynamic_id)
        except ValueError:
            continue
        if oid:
            return oid
    return None


def revoke(direction,gid,*,owner,policy,message_id):
    gid=ident(gid)
    def apply(db,now):
        row=db.execute("SELECT dynamic_id FROM project_activity_grants WHERE grant_id=? AND owner=? AND chat=?",
            (gid,owner,policy.chat_id)).fetchone()
        require(row is not None,"activity_grant_not_found")
        db.execute("UPDATE project_activity_grants SET revoked=1 WHERE grant_id=?",(gid,))
        return gid
    return direction.kernel.change(owner,policy,message_id,"project_activity_revoked",dict(grant_id=gid),apply)


def command(direction,verb,arg,*,owner,policy,message_id):
    words=arg.split()
    if verb=="direction-activity":
        require(len(words)==6 and all(x.isascii() and x.isdigit() and len(x)<=2 for x in words[4:]),
            "activity_syntax")
        gid=grant(direction,*words[:4],int(words[4]),int(words[5]),owner=owner,policy=policy,message_id=message_id)
        return "Activity grant recorded · "+gid+" · separate Dynamic Native grant required; no launch observed"
    if verb=="direction-activity-stop":
        require(len(words)==1,"activity_syntax")
        gid=revoke(direction,words[0],owner=owner,policy=policy,message_id=message_id)
        return "Activity grant revoked · "+gid+" · new execution fenced; submitted effects may persist"
    require(verb=="direction-activity-show" and len(words)==1,"activity_syntax")
    with direction.kernel.transaction() as db:
        g=binding(db,ident(words[0]))
        require(g is not None and g["owner"]==owner and g["chat"]==policy.chat_id,"activity_grant_not_found")
        direction._read(db,g["project_id"],owner,policy)
        rows=db.execute("""SELECT commitment_id,objective_id FROM project_activity_admissions
            WHERE dynamic_id=? ORDER BY created_at,commitment_id""",(g["dynamic_id"],)).fetchall()
        lines=["Activity grant · "+g["grant_id"],"Direction: "+g["direction_sha256"],
            "Admission budget: "+str(len(rows))+"/"+str(g["limit"]),
            "Expires: "+str(g["expires_at"])+" · revoked: "+str(g["revoked"]),
            "Local grant scope current: "+str(_live(g,policy,int(direction.kernel.clock()))),
            "Native lane only · admission is not execution"]+[cid+" · "+oid for cid,oid in rows]
        # Historical read-through of the original assessment ledger, not
        # a second mutable result store or authority to complete a project.
        with closing(direction.store.connect()) as other:
            other.execute("BEGIN")
            from collaboration_dynamic_objective import projection
            for assessment in projection(other,g["dynamic_id"]):
                result=assessment["assessment"]
                lines.append("Historical assessment · "+assessment["id"]+" · "+assessment["state"]
                    +(" · "+result["recommendation"] if result else ""))
        return "\n".join(lines)
