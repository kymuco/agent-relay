"""Exact full-manifest proposal exchange for an already agreed direction.

A proposal is data only. It is never a vote, grant, or automatic revision.
Owner adoption can atomically prepare the received manifest and queue a
single vote under explicit bounded authority.
"""
import hashlib
from collaboration_protocol import encode,decode,manifest_digest,DIGEST_RE,matches
from collaboration_commitment_negotiation import render_message,read_message
from collaboration_commitments import positive
from project_kernel import ident,require,canonical
from project_shared_direction import manifest

PROPOSAL="agentrelay.shared-project-direction-proposal.v1"
FRESH_SECONDS=180


def proposal(m,actor):
    manifest(m)
    require(m["revision"]>1 and actor in m["participants"],"direction_proposal_scope")
    sha=manifest_digest(m)
    eid=hashlib.sha256(encode([PROPOSAL,sha,actor])).hexdigest()[:32]
    return dict(protocol=PROPOSAL,event_id=eid,direction_id=m["id"],revision=m["revision"],
        manifest_sha256=sha,actor=actor,kind="propose",manifest=m)


def proposal_wire(m,actor):
    return render_message(proposal(m,actor),"Propose shared project direction "+m["id"]+" rev "+str(m["revision"]))


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS project_direction_proposals(
        event_id TEXT PRIMARY KEY,direction_id TEXT NOT NULL REFERENCES project_shared_directions(direction_id),
        revision INTEGER NOT NULL,actor TEXT NOT NULL,sha TEXT NOT NULL,manifest BLOB NOT NULL,
        repository_id INTEGER NOT NULL,remote_id INTEGER NOT NULL,author_id INTEGER NOT NULL,
        body TEXT NOT NULL,observed_at INTEGER NOT NULL,
        UNIQUE(direction_id,revision,actor),UNIQUE(repository_id,remote_id))""")


def proposal_receipts(db,m,actor):
    return [dict(event_id=r[0],remote_id=r[1],author_id=r[2]) for r in db.execute(
        """SELECT event_id,remote_id,author_id FROM project_direction_proposals
        WHERE direction_id=? AND revision=? AND actor=? AND sha=?""",
        (m["id"],m["revision"],actor,manifest_digest(m)))]


def observe_proposals(db,direction,base,rows,actual):
    # Independent immutable receipts are reconciled even after adoption.
    for remote,author,body in db.execute("""SELECT remote_id,author_id,body FROM project_direction_proposals
        WHERE direction_id=?""",(base["id"],)):
        require(actual.get(remote)==(author,body),"direction_proposal_changed")
    latest,active=direction._heads(db,base)
    for r in sorted(rows,key=lambda x:x["remote_id"]):
        if r["author_id"] not in base["participants"].values():
            continue
        e=read_message(r["body"])
        if not e or e.get("protocol")!=PROPOSAL or e.get("direction_id")!=base["id"]:
            continue
        m=manifest(e.get("manifest"))
        actor=e.get("actor")
        require(isinstance(actor,str) and actor in m["participants"] and e==proposal(m,actor)
            and r["author_id"]==base["participants"].get(actor)
            and all(m[k]==base[k] for k in ("id","repository","repository_id","number","participants"))
            and positive(r["remote_id"]),"direction_proposal_identity")
        rev=m["revision"]
        # Wait for the predecessor to be agreed locally. Do not let a
        # future proposal manufacture a missing revision or vote.
        if active is None or rev>active["revision"]+1:
            continue
        prev=direction._revision(db,base,rev-1)
        require(m["previous_sha256"]==manifest_digest(prev)
            and any(m[k]!=prev[k] for k in ("direction","criteria")),"direction_proposal_predecessor")
        v=(e["event_id"],base["id"],rev,actor,e["manifest_sha256"],encode(m),
            base["repository_id"],r["remote_id"],r["author_id"],r["body"])
        old=db.execute("""SELECT event_id,direction_id,revision,actor,sha,manifest,repository_id,remote_id,author_id,body
            FROM project_direction_proposals WHERE direction_id=? AND revision=? AND actor=?""",
            (base["id"],rev,actor)).fetchone()
        if old:
            require(old==v,"direction_proposal_conflict")
            continue
        for table in ("project_shared_direction_votes","project_direction_revision_votes"):
            require(not db.execute("SELECT 1 FROM "+table+" WHERE repository_id=? AND remote_id=?",
                (base["repository_id"],r["remote_id"])).fetchone(),"direction_proposal_receipt_conflict")
        db.execute("INSERT INTO project_direction_proposals VALUES (?,?,?,?,?,?,?,?,?,?,?)",v+(int(direction.kernel.clock()),))


def _read(db,direction,base,eid):
    r=db.execute("""SELECT actor,sha,manifest,remote_id,author_id,body,observed_at
        FROM project_direction_proposals WHERE direction_id=? AND event_id=?""",
        (base["id"],ident(eid))).fetchone()
    require(r is not None,"direction_proposal_not_found")
    m=manifest(decode(r[2]))
    e=proposal(m,r[0])
    require(e["event_id"]==eid and e["manifest_sha256"]==r[1] and read_message(r[5])==e
        and r[4]==base["participants"].get(r[0]),"direction_proposal_corrupt")
    return dict(event_id=eid,actor=r[0],manifest_sha256=r[1],manifest=m,remote_id=r[3],
        author_id=r[4],observed_at=r[6],authority="none")


def list_proposals(direction,pid,*,owner,policy):
    with direction.kernel.transaction() as db:
        base,_,_=direction._read(db,pid,owner,policy)
        latest,active=direction._heads(db,base)
        # Most recent eight records. Older records stay available by ID.
        ids=db.execute("""SELECT event_id FROM project_direction_proposals WHERE direction_id=?
            ORDER BY revision DESC,actor LIMIT 8""",(base["id"],)).fetchall()
        return dict(active_revision=active["revision"] if active else None,
            latest_revision=latest["revision"],items=[_read(db,direction,base,r[0]) for r in ids])


def show(direction,pid,eid,*,owner,policy):
    with direction.kernel.transaction() as db:
        base,_,_=direction._read(db,pid,owner,policy)
        return _read(db,direction,base,eid)


def adopt(direction,pid,eid,sha,minutes,*,owner,policy,message_id):
    from project_direction_outbox import insert
    require(direction.publish_enabled and direction.transport_connected,"direction_publication_disabled")
    require(matches(sha,DIGEST_RE) and type(minutes) is int and 1<=minutes<=60,"direction_publish_limits")
    pid,eid=ident(pid),ident(eid)
    def apply(db,now):
        base,_,_=direction._read(db,pid,owner,policy,writable=True)
        p=_read(db,direction,base,eid)
        m=p["manifest"]
        require(p["actor"]!=direction.store.agent and p["manifest_sha256"]==sha,"direction_proposal_adoption_scope")
        scan=db.execute("SELECT attempted_at,state FROM project_direction_scans WHERE direction_id=?",
            (base["id"],)).fetchone()
        require(scan is not None and scan[1]=="observed" and 0<=now-scan[0]<=FRESH_SECONDS
            and p["observed_at"]<=scan[0],"direction_proposal_scan_stale")
        latest,active=direction._heads(db,base)
        require(active is not None and latest==active and m["revision"]==active["revision"]+1
            and m["previous_sha256"]==manifest_digest(active),"direction_proposal_adoption_stale")
        direction._route(m)
        db.execute("INSERT INTO project_direction_revisions VALUES (?,?,?,?,?)",
            (m["id"],m["revision"],encode(m),sha,now))
        # The owner explicitly consents to this exact proposal AND vote;
        # a failure in the outbox insertion rolls preparation back too.
        return insert(db,direction,m,owner,policy,now,minutes)
    return direction.kernel.change(owner,policy,message_id,"shared_direction_adopt",
        dict(project_id=pid,event_id=eid,manifest_sha256=sha,minutes=minutes),apply)


def command(direction,verb,arg,*,owner,policy,message_id):
    words=arg.split()
    args=dict(owner=owner,policy=policy)
    if verb=="direction-proposals":
        require(len(words)==1,"direction_proposal_syntax")
        v=list_proposals(direction,words[0],**args)
        return "\n".join(["Observed proposals · no authority"]+
            [f'{p["event_id"]} · rev {p["manifest"]["revision"]} · {p["actor"]}\nSHA-256: {p["manifest_sha256"]}'
             for p in v["items"]])
    if verb=="direction-proposal":
        require(len(words) in (2,3) and (len(words)==2 or words[2]=="criteria"),"direction_proposal_syntax")
        p=show(direction,*words[:2],**args)
        m=p["manifest"]
        if len(words)==3:
            return "\n".join(["Criteria · "+p["manifest_sha256"]]+
                [f'{i+1}. {c}' for i,c in enumerate(m["criteria"])])
        return canonical({**p,"manifest":{k:v for k,v in m.items() if k!="criteria"},
            "criteria_count":len(m["criteria"])})
    require(verb=="direction-adopt" and len(words)==4 and words[3].isascii() and words[3].isdigit()
        and len(words[3])<=2,"direction_proposal_syntax")
    eid=adopt(direction,*words[:3],int(words[3]),message_id=message_id,**args)
    return "Peer proposal locally prepared · vote queued "+eid+" · bilateral agreement not yet observed"
