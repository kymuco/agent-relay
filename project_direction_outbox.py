"""NA-09.7b2a: durable one-shot publication of an exact prepared vote.

No model permission, no resend of a claimed effect, no acknowledgement from
POST response. Only full independent route observation confirms a send.
"""
from project_kernel import ident,require
from collaboration_protocol import manifest_digest,DIGEST_RE,matches
from collaboration_commitment_negotiation import render_message
from project_shared_direction import vote


def initialize(db):
    schema="""CREATE TABLE IF NOT EXISTS project_direction_outbox(
        event_id TEXT PRIMARY KEY,direction_id TEXT NOT NULL REFERENCES project_shared_directions(direction_id),
        revision INTEGER NOT NULL,actor TEXT NOT NULL,manifest_sha256 TEXT NOT NULL,
        body TEXT NOT NULL,owner INTEGER NOT NULL,chat INTEGER NOT NULL,generation INTEGER NOT NULL,
        created_at INTEGER NOT NULL,expires_at INTEGER NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('queued','claimed','observed','expired','superseded')),
        claimed_at INTEGER,remote_id INTEGER,
        UNIQUE(direction_id,revision,actor))"""
    db.execute(schema)
    db.execute(schema.replace("project_direction_outbox","project_direction_proposal_outbox"))


def table(kind):
    require(kind in ("vote","proposal"),"direction_publication_kind")
    return "project_direction_outbox" if kind=="vote" else "project_direction_proposal_outbox"


def event_wire(m,actor,kind):
    if kind=="vote":
        return vote(m,actor),wire(m,actor)
    from project_direction_proposals import proposal,proposal_wire
    return proposal(m,actor),proposal_wire(m,actor)


def receipts(db,direction,m,actor,kind):
    if kind=="vote":
        return [r for r in direction._receipts(db,m) if r["actor"]==actor]
    from project_direction_proposals import proposal_receipts
    return proposal_receipts(db,m,actor)


def wire(m,actor):
    return render_message(vote(m,actor),"Accept shared project direction "+m["id"]+" rev "+str(m["revision"]))


def status(db,m,actor,kind="vote"):
    r=db.execute("SELECT event_id,state,expires_at,claimed_at,remote_id FROM "+table(kind)+
        " WHERE direction_id=? AND revision=? AND actor=?",(m["id"],m["revision"],actor)).fetchone()
    return dict(zip(("event_id","state","expires_at","claimed_at","remote_id"),r)) if r else None


def insert(db,direction,m,owner,policy,now,minutes,kind="vote"):
    actor=direction.store.agent
    e,body=event_wire(m,actor,kind)
    require(not receipts(db,direction,m,actor,kind),"direction_event_already_observed")
    require(status(db,m,actor,kind) is None,"direction_publication_already_recorded")
    db.execute("INSERT INTO "+table(kind)+"""
        (event_id,direction_id,revision,actor,manifest_sha256,body,owner,chat,generation,created_at,expires_at,state)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,'queued')""",(e["event_id"],m["id"],m["revision"],actor,
        manifest_digest(m),body,owner,policy.chat_id,policy.generation,now,now+minutes*60))
    return e["event_id"]


def queue(direction,pid,sha,minutes,*,owner,policy,message_id,kind="vote"):
    require(direction.publish_enabled and direction.transport_connected,"direction_publication_disabled")
    require(matches(sha,DIGEST_RE) and type(minutes) is int and 1<=minutes<=60,"direction_publish_limits")
    pid=ident(pid)
    def apply(db,now):
        base,_,_=direction._read(db,pid,owner,policy,writable=True)
        m,_=direction._heads(db,base)
        require(manifest_digest(m)==sha,"direction_publish_stale")
        direction._route(m)
        require(kind=="vote" or m["revision"]>1,"direction_proposal_initial_unsupported")
        return insert(db,direction,m,owner,policy,now,minutes,kind)
    return direction.kernel.change(owner,policy,message_id,
        "shared_direction_publish" if kind=="vote" else "shared_direction_propose",
        dict(project_id=pid,manifest_sha256=sha,minutes=minutes),apply)


def reconcile(db,direction,base,actual,kind="vote"):
    # Preserve exact prior claims. An independently posted, identical
    # vote may satisfy a queued or expired intent; no new POST is needed.
    rows=db.execute("SELECT event_id,revision,actor,body,state,manifest_sha256 FROM "+table(kind)+
        " WHERE direction_id=?",(base["id"],)).fetchall()
    for eid,rev,actor,body,state,sha in rows:
        m=direction._revision(db,base,rev)
        if kind=="proposal" and manifest_digest(m)!=sha:
            from project_direction_conflicts import archived_manifest
            m=archived_manifest(db,base,rev,sha)
        require(manifest_digest(m)==sha,"direction_outbox_manifest")
        observed=receipts(db,direction,m,actor,kind)
        if not observed:
            continue
        r=observed[0]
        require(r["event_id"]==eid and actual.get(r["remote_id"])==(r["author_id"],body),
            "direction_outbox_receipt_conflict")
        db.execute("UPDATE "+table(kind)+" SET state='observed',remote_id=? WHERE event_id=?",
            (r["remote_id"],eid))


def claim(db,direction,base,m,owner,policy,kind="vote"):
    now=int(direction.kernel.clock())
    did=base["id"]
    # An unresolved claim blocks further publication for this direction.
    if any(db.execute("SELECT 1 FROM "+table(k)+" WHERE direction_id=? AND state='claimed'",(did,)).fetchone()
            for k in ("vote","proposal")):
        return None
    tab=table(kind)
    db.execute("UPDATE "+tab+" SET state='expired' WHERE direction_id=? AND state='queued' AND expires_at<=?",(did,now))
    db.execute("UPDATE "+tab+" SET state='superseded' WHERE direction_id=? AND state='queued' AND revision!=?",(did,m["revision"]))
    if kind=="vote":
        from project_direction_conflicts import vote_allowed
        if not vote_allowed(db,direction,m):
            return None
        proposal_state=status(db,m,direction.store.agent,"proposal")
        if proposal_state and proposal_state["state"]!="observed":
            return None
    r=db.execute("""SELECT event_id,body,manifest_sha256,owner,chat,generation,created_at,expires_at
        FROM """+tab+" WHERE direction_id=? AND revision=? AND actor=? AND state='queued'",
        (did,m["revision"],direction.store.agent)).fetchone()
    if not r:
        return None
    eid,body,sha,stored_owner,chat,gen,created,expires=r
    e,expected_body=event_wire(m,direction.store.agent,kind)
    require((stored_owner,chat,gen)==(owner,policy.chat_id,policy.generation)
        and sha==manifest_digest(m) and body==expected_body
        and eid==e["event_id"],"direction_outbox_scope")
    if not created<=now<expires:
        return None
    from project_direction_cognition import publication_live
    if not publication_live(db,direction,eid,policy,now,kind=kind):
        return None
    require(not receipts(db,direction,m,direction.store.agent,kind),"direction_outbox_observed")
    require(db.execute("UPDATE "+tab+" SET state='claimed',claimed_at=? WHERE event_id=? AND state='queued'",
        (now,eid)).rowcount==1,"direction_outbox_claim")
    return dict(event_id=eid,body=body,manifest_sha256=sha,project_id=db.execute(
        "SELECT project_id FROM project_shared_directions WHERE direction_id=?",(did,)).fetchone()[0],
        owner=owner,revision=m["revision"],claimed_at=now,kind=kind)


def live(direction,c,policy):
    if not direction.publish_enabled or not direction.transport_connected:
        return False
    with direction.kernel.transaction() as db:
        base,_,_=direction._read(db,c["project_id"],c["owner"],policy,writable=True)
        m,_=direction._heads(db,base)
        direction._route(m)
        kind=c.get("kind","vote")
        e,expected_body=event_wire(m,direction.store.agent,kind)
        r=db.execute("""SELECT state,body,manifest_sha256,owner,chat,generation,created_at,expires_at,claimed_at
            FROM """+table(kind)+" WHERE event_id=?",(c["event_id"],)).fetchone()
        now=int(direction.kernel.clock())
        from project_direction_conflicts import vote_allowed
        return bool(r and r[:6]==("claimed",c["body"],c["manifest_sha256"],c["owner"],policy.chat_id,policy.generation)
            and r[6]<=now<r[7] and r[8]==c["claimed_at"]
            and m["revision"]==c["revision"] and manifest_digest(m)==c["manifest_sha256"]
            and c["event_id"]==e["event_id"] and c["body"]==expected_body
            and not receipts(db,direction,m,direction.store.agent,kind)
            and (kind!="vote" or vote_allowed(db,direction,m))
            and __import__("project_direction_cognition").publication_live(
                db,direction,c["event_id"],policy,now,kind=kind))
