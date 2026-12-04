"""NA-09.7b2a: durable one-shot publication of an exact prepared vote.

No model permission, no resend of a claimed effect, no acknowledgement from
POST response. Only full independent route observation confirms a send.
"""
from project_kernel import ident,require
from collaboration_protocol import manifest_digest,DIGEST_RE,matches
from collaboration_commitment_negotiation import render_message
from project_shared_direction import vote


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS project_direction_outbox(
        event_id TEXT PRIMARY KEY,direction_id TEXT NOT NULL REFERENCES project_shared_directions(direction_id),
        revision INTEGER NOT NULL,actor TEXT NOT NULL,manifest_sha256 TEXT NOT NULL,
        body TEXT NOT NULL,owner INTEGER NOT NULL,chat INTEGER NOT NULL,generation INTEGER NOT NULL,
        created_at INTEGER NOT NULL,expires_at INTEGER NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('queued','claimed','observed','expired','superseded')),
        claimed_at INTEGER,remote_id INTEGER,
        UNIQUE(direction_id,revision,actor))""")


def wire(m,actor):
    return render_message(vote(m,actor),"Accept shared project direction "+m["id"]+" rev "+str(m["revision"]))


def status(db,m,actor):
    r=db.execute("""SELECT event_id,state,expires_at,claimed_at,remote_id FROM project_direction_outbox
        WHERE direction_id=? AND revision=? AND actor=?""",(m["id"],m["revision"],actor)).fetchone()
    return dict(zip(("event_id","state","expires_at","claimed_at","remote_id"),r)) if r else None


def queue(direction,pid,sha,minutes,*,owner,policy,message_id):
    require(direction.publish_enabled and direction.transport_connected,"direction_publication_disabled")
    require(matches(sha,DIGEST_RE) and type(minutes) is int and 1<=minutes<=60,"direction_publish_limits")
    pid=ident(pid)
    def apply(db,now):
        base,_,_=direction._read(db,pid,owner,policy,writable=True)
        m,_=direction._heads(db,base)
        require(manifest_digest(m)==sha,"direction_publish_stale")
        direction._route(m)
        actor=direction.store.agent
        e=vote(m,actor)
        require(not any(r["actor"]==actor for r in direction._receipts(db,m)),"direction_vote_already_observed")
        require(status(db,m,actor) is None,"direction_publication_already_recorded")
        db.execute("""INSERT INTO project_direction_outbox
            (event_id,direction_id,revision,actor,manifest_sha256,body,owner,chat,generation,created_at,expires_at,state)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,'queued')""",(e["event_id"],m["id"],m["revision"],actor,sha,wire(m,actor),
            owner,policy.chat_id,policy.generation,now,now+minutes*60))
        return e["event_id"]
    return direction.kernel.change(owner,policy,message_id,"shared_direction_publish",
        dict(project_id=pid,manifest_sha256=sha,minutes=minutes),apply)


def reconcile(db,direction,base,actual):
    # Preserve exact prior claims. An independently posted, identical
    # vote may satisfy a queued or expired intent; no new POST is needed.
    rows=db.execute("""SELECT event_id,revision,actor,body,state FROM project_direction_outbox
        WHERE direction_id=?""",(base["id"],)).fetchall()
    for eid,rev,actor,body,state in rows:
        m=direction._revision(db,base,rev)
        receipts=[r for r in direction._receipts(db,m) if r["actor"]==actor]
        if not receipts:
            continue
        r=receipts[0]
        require(r["event_id"]==eid and actual.get(r["remote_id"])==(r["author_id"],body),
            "direction_outbox_receipt_conflict")
        db.execute("UPDATE project_direction_outbox SET state='observed',remote_id=? WHERE event_id=?",
            (r["remote_id"],eid))


def claim(db,direction,base,m,owner,policy):
    now=int(direction.kernel.clock())
    did=base["id"]
    # An unresolved claim blocks further publication for this direction.
    if db.execute("SELECT 1 FROM project_direction_outbox WHERE direction_id=? AND state='claimed'",(did,)).fetchone():
        return None
    db.execute("""UPDATE project_direction_outbox SET state='expired'
        WHERE direction_id=? AND state='queued' AND expires_at<=?""",(did,now))
    db.execute("""UPDATE project_direction_outbox SET state='superseded'
        WHERE direction_id=? AND state='queued' AND revision!=?""",(did,m["revision"]))
    r=db.execute("""SELECT event_id,body,manifest_sha256,owner,chat,generation,created_at,expires_at
        FROM project_direction_outbox WHERE direction_id=? AND revision=? AND actor=? AND state='queued'""",
        (did,m["revision"],direction.store.agent)).fetchone()
    if not r:
        return None
    eid,body,sha,stored_owner,chat,gen,created,expires=r
    require((stored_owner,chat,gen)==(owner,policy.chat_id,policy.generation)
        and sha==manifest_digest(m) and body==wire(m,direction.store.agent)
        and eid==vote(m,direction.store.agent)["event_id"],"direction_outbox_scope")
    if not created<=now<expires:
        return None
    require(not any(v["actor"]==direction.store.agent for v in direction._receipts(db,m)),"direction_outbox_observed")
    require(db.execute("UPDATE project_direction_outbox SET state='claimed',claimed_at=? WHERE event_id=? AND state='queued'",
        (now,eid)).rowcount==1,"direction_outbox_claim")
    return dict(event_id=eid,body=body,manifest_sha256=sha,project_id=db.execute(
        "SELECT project_id FROM project_shared_directions WHERE direction_id=?",(did,)).fetchone()[0],
        owner=owner,revision=m["revision"],claimed_at=now)


def live(direction,c,policy):
    if not direction.publish_enabled or not direction.transport_connected:
        return False
    with direction.kernel.transaction() as db:
        base,_,_=direction._read(db,c["project_id"],c["owner"],policy,writable=True)
        m,_=direction._heads(db,base)
        direction._route(m)
        r=db.execute("""SELECT state,body,manifest_sha256,owner,chat,generation,created_at,expires_at,claimed_at
            FROM project_direction_outbox WHERE event_id=?""",(c["event_id"],)).fetchone()
        now=int(direction.kernel.clock())
        return bool(r and r[:6]==("claimed",c["body"],c["manifest_sha256"],c["owner"],policy.chat_id,policy.generation)
            and r[6]<=now<r[7] and r[8]==c["claimed_at"]
            and m["revision"]==c["revision"] and manifest_digest(m)==c["manifest_sha256"]
            and c["body"]==wire(m,direction.store.agent)
            and not any(v["actor"]==direction.store.agent for v in direction._receipts(db,m)))
