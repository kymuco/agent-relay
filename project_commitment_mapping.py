"""NA-09.7c1: immutable historical commitment -> local objective mapping.

The dynamic ledger and project journal are separate SQLite databases.
Capture one consistent local dynamic read snapshot, not a live lease.
The owner explicitly declares the relationship to the agreed direction.
No dynamic dispatch, native grant, report or acceptance is created here.
"""
import json
import uuid
from contextlib import closing

from collaboration_protocol import decode,manifest_digest,DIGEST_RE,matches
from collaboration_commitments import objective,validate,overlap
from collaboration_commitment_negotiation import read_message
from project_kernel import canonical,ident,require
from project_mission_fence import exists


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS project_commitment_mappings(
        objective_id TEXT PRIMARY KEY REFERENCES project_objectives(id),
        project_id TEXT NOT NULL REFERENCES persistent_projects(id),
        dynamic_objective_id TEXT NOT NULL,commitment_id TEXT NOT NULL,
        body TEXT NOT NULL,created_at INTEGER NOT NULL,
        UNIQUE(dynamic_objective_id,commitment_id))""")


def mapped(db,oid):
    return exists(db,"project_commitment_mappings") and bool(db.execute(
        "SELECT 1 FROM project_commitment_mappings WHERE objective_id=?",(oid,)).fetchone())


def context(db,oid):
    if not mapped(db,oid):
        return None
    r=db.execute("""SELECT project_id,dynamic_objective_id,commitment_id,body
        FROM project_commitment_mappings WHERE objective_id=?""",(oid,)).fetchone()
    v=json.loads(r[3])
    require((v["project_id"],v["dynamic"]["id"],v["commitment_id"])==r[:3]
        and v["objective_id"]==oid,"commitment_mapping_identity")
    return v


def _event(db,m,cid,eid,accounts,routes):
    r=db.execute("""SELECT e.body,e.author_id,e.repository_id,r.number,r.remote_id,r.author_id,r.body
        FROM dynamic_events e JOIN dynamic_receipts r ON r.event_id=e.event_id
        AND r.repository_id=e.repository_id WHERE e.event_id=? AND e.objective_id=? AND e.commitment_id=?""",
        (eid,m["id"],cid)).fetchone()
    require(r is not None,"commitment_mapping_receipt_missing")
    e=validate(decode(r[0]),m)
    require(e["event_id"]==eid and r[1]==r[5]==accounts.get(e["actor"])
        and r[2]==m["repository_id"] and r[3] in routes and read_message(r[6])==e,
        "commitment_mapping_receipt_identity")
    return dict(event=e,author_id=r[1],repository_id=r[2],number=r[3],remote_id=r[4])


def snapshot(direction,active,oid,sha,cid,accepted,owner,policy,now):
    """Read-only observation from the existing dynamic negotiation database."""
    store=direction.store
    with closing(store.connect()) as db:
        db.execute("BEGIN")
        require(all(exists(db,t) for t in ("dynamic_objectives","dynamic_commitments","dynamic_events",
            "dynamic_negotiation","dynamic_receipts")),"commitment_mapping_ledger_unavailable")
        row=db.execute("""SELECT o.body,o.owner,o.generation,o.deadline,o.closed,n.routes
            FROM dynamic_objectives o JOIN dynamic_negotiation n ON n.objective_id=o.id WHERE o.id=?""",
            (oid,)).fetchone()
        require(row is not None and row[1]==owner and row[2]==policy.generation and not row[4],
            "commitment_mapping_dynamic_scope")
        m=objective(decode(row[0]))
        routes=decode(row[5])
        require(m["id"]==oid and manifest_digest(m)==sha and m["created_at"]<=now<row[3]<=m["deadline"]
            and m["repository"]==active["repository"] and m["repository_id"]==active["repository_id"]
            and set(m["participants"])==set(active["participants"])
            and isinstance(routes,list) and bool(routes) and active["number"] not in routes,
            "commitment_mapping_dynamic_identity")
        require(all(store.accounts.get(a)==uid for a,uid in active["participants"].items()),
            "commitment_mapping_accounts")
        graph={k:decode(raw) for k,raw in db.execute(
            "SELECT id,body FROM dynamic_commitments WHERE objective_id=?",(oid,))}
        c=graph.get(cid)
        require(c is not None and c["id"]==cid and c["state"]=="accepted" and c["last_event_id"]==accepted,
            "commitment_mapping_not_accepted")
        offer=c["offer"]
        require(offer["performer"]==store.agent and c["proposer"]!=store.agent
            and now<offer["deadline"]<=row[3],"commitment_mapping_performer")
        require(all(k in graph and graph[k]["state"]=="acknowledged" for k in offer["dependencies"]),
            "commitment_mapping_dependencies")
        if offer["mode"]=="development":
            require(not any(k!=cid and v["state"] in ("accepted","reported","release_requested")
                and any(overlap(x,y) for x in offer["paths"] for y in v["offer"]["paths"])
                for k,v in graph.items()),"commitment_mapping_path_conflict")
        ac=_event(db,m,cid,accepted,store.accounts,routes)
        of=_event(db,m,cid,ac["event"]["previous"],store.accounts,routes)
        require(ac["event"]["kind"]=="accept" and ac["event"]["actor"]==store.agent
            and of["event"]["kind"]=="offer" and of["event"]["actor"]==c["proposer"]
            and of["event"]["payload"]==offer and of["number"]==ac["number"],
            "commitment_mapping_causal_identity")
        return dict(dynamic=m,dynamic_sha256=sha,commitment_id=cid,offer=offer,offer_receipt=of,
            accept_receipt=ac,dependencies=[dict(id=k,last_event_id=graph[k]["last_event_id"])
                for k in offer["dependencies"]],local_dynamic_deadline=row[3],snapshot_at=now)


def insert_mapping(db,direction,pid,active,snap,owner,policy,now,message_id,source):
    """Transaction-owned immutable mapping; callers validate authority and snapshot."""
    oid=uuid.uuid4().hex
    offer=snap["offer"]
    v=dict(**snap,project_id=pid,objective_id=oid,owner=owner,generation=policy.generation,
        direction=active,direction_sha256=manifest_digest(active),direction_receipts=direction._receipts(db,active),
        source=source,source_message_id=message_id,execution_authorized=False,
        semantic_certification=False,current_remote_authority=False)
    db.execute("INSERT INTO project_objectives VALUES (?,?,?,?,?)",
        (oid,pid,offer["goal"],canonical(offer["criteria"]),now))
    db.execute("INSERT INTO project_commitment_mappings VALUES (?,?,?,?,?,?)",
        (oid,pid,snap["dynamic"]["id"],snap["commitment_id"],canonical(v),now))
    return oid


def create(direction,pid,direction_sha,dynamic_id,dynamic_sha,cid,accepted,*,owner,policy,message_id):
    pid,dynamic_id,cid,accepted=map(ident,(pid,dynamic_id,cid,accepted))
    require(matches(direction_sha,DIGEST_RE) and matches(dynamic_sha,DIGEST_RE),"commitment_mapping_digest")
    require(direction.transport_connected,"commitment_mapping_observation_disabled")
    def apply(db,now):
        base,_,_=direction._read(db,pid,owner,policy,writable=True)
        _,active=direction._heads(db,base)
        require(active is not None and manifest_digest(active)==direction_sha,"commitment_mapping_direction_stale")
        scan=db.execute("SELECT attempted_at,state FROM project_direction_scans WHERE direction_id=?",
            (base["id"],)).fetchone()
        require(scan is not None and scan[1]=="observed" and 0<=now-scan[0]<=180,
            "commitment_mapping_scan_stale")
        direction._route(active)
        require(not db.execute("""SELECT 1 FROM project_commitment_mappings
            WHERE dynamic_objective_id=? AND commitment_id=?""",(dynamic_id,cid)).fetchone(),
            "commitment_mapping_already_exists")
        from project_distributed_activity import binding
        require(binding(db,dynamic_id) is None,"commitment_mapping_activity_bound")
        snap=snapshot(direction,active,dynamic_id,dynamic_sha,cid,accepted,owner,policy,now)
        return insert_mapping(db,direction,pid,active,snap,owner,policy,now,message_id,
            "owner_mapped_historical_commitment")
    return direction.kernel.change(owner,policy,message_id,"project_commitment_mapped",
        dict(project_id=pid,direction_sha256=direction_sha,dynamic_objective_id=dynamic_id,
            dynamic_sha256=dynamic_sha,commitment_id=cid,accept_event_id=accepted),apply)


def list_mappings(direction,pid,*,owner,policy):
    with direction.kernel.transaction() as db:
        direction._read(db,pid,owner,policy)
        return [context(db,r[0]) for r in db.execute("""SELECT objective_id FROM project_commitment_mappings
            WHERE project_id=? ORDER BY created_at DESC,objective_id LIMIT 10""",(pid,))]


def show(direction,oid,*,owner,policy):
    with direction.kernel.transaction() as db:
        v=context(db,ident(oid))
        require(v is not None,"commitment_mapping_not_found")
        direction._read(db,v["project_id"],owner,policy)
        return v


def command(direction,verb,arg,*,owner,policy,message_id):
    words=arg.split()
    args=dict(owner=owner,policy=policy)
    if verb=="direction-map":
        require(len(words)==6,"commitment_mapping_syntax")
        oid=create(direction,*words,**args,message_id=message_id)
        return "Commitment mapped · "+oid+" · historical metadata only; no execution authority"
    if verb=="direction-mappings":
        require(len(words)==1,"commitment_mapping_syntax")
        return "\n".join(["Commitment mappings · historical"]+
            [v["objective_id"]+" · "+v["commitment_id"]+" · "+v["offer"]["mode"]
             for v in list_mappings(direction,words[0],**args)])
    require(verb=="direction-mapping" and len(words)==1,"commitment_mapping_syntax")
    v=show(direction,words[0],**args)
    return "\n".join(["Commitment mapping · "+v["objective_id"],
        "Direction: "+v["direction_sha256"],"Dynamic objective: "+v["dynamic"]["id"],
        "Commitment: "+v["commitment_id"],"Accept event: "+v["accept_receipt"]["event"]["event_id"],
        "Goal: "+v["offer"]["goal"],"Paths: "+", ".join(v["offer"]["paths"]),
        "Historical snapshot · no execution authority"])
