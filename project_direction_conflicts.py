"""NA-09.7b2b3: pre-vote conflict resolution, never retract an issued vote.

An unvoted local candidate is not an agreed revision. Archive the exact
candidate before selecting the deterministic peer candidate. No automatic
semantic preference or execution authority. Post-vote forks fail closed.
"""
from collaboration_protocol import manifest_digest,decode,encode,DIGEST_RE,matches
from project_kernel import ident,require
from project_shared_direction import manifest
from project_direction_proposals import _read as read_proposal,FRESH_SECONDS


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS project_direction_candidate_archive(
        direction_id TEXT NOT NULL,revision INTEGER NOT NULL,sha TEXT NOT NULL,body BLOB NOT NULL,
        prepared_at INTEGER NOT NULL,replaced_at INTEGER NOT NULL,replacement_sha TEXT NOT NULL,
        peer_event_id TEXT NOT NULL,owner INTEGER NOT NULL,source_message_id INTEGER NOT NULL,
        PRIMARY KEY(direction_id,revision),
        FOREIGN KEY(direction_id,revision) REFERENCES project_direction_revisions(direction_id,revision))""")


def archived_manifest(db,base,rev,sha):
    row=db.execute("""SELECT body FROM project_direction_candidate_archive
        WHERE direction_id=? AND revision=? AND sha=?""",(base["id"],rev,sha)).fetchone()
    require(row is not None,"direction_archive_missing")
    m=manifest(decode(row[0]))
    require(m["revision"]==rev and m["id"]==base["id"] and manifest_digest(m)==sha,
        "direction_archive_identity")
    return m


def proposals(db,direction,m):
    ids=db.execute("""SELECT event_id FROM project_direction_proposals
        WHERE direction_id=? AND revision=? ORDER BY actor""",(m["id"],m["revision"])).fetchall()
    return [read_proposal(db,direction,m,eid) for eid, in ids]


def choice(db,direction,m):
    ps=proposals(db,direction,m)
    if len(ps)==2 and ps[0]["manifest_sha256"]!=ps[1]["manifest_sha256"]:
        # Both independently derive the same tie-break. This is a
        # protocol ordering, not an evaluation of proposal quality.
        return ps[0]
    return None


def vote_allowed(db,direction,m):
    if m["revision"]==1:
        return True
    ps=proposals(db,direction,m)
    sha=manifest_digest(m)
    preferred=choice(db,direction,m)
    if preferred is None:
        # One observed different proposal is enough to suspend a vote
        # until both candidates can be compared.
        return not any(p["manifest_sha256"]!=sha for p in ps)
    if preferred["manifest_sha256"]!=sha:
        return False
    if preferred["actor"]!=direction.store.agent:
        # The nonpreferred proposer must first explicitly adopt the
        # preferred candidate and may then send its matching vote.
        r=db.execute("""SELECT replacement_sha FROM project_direction_candidate_archive
            WHERE direction_id=? AND revision=?""",(m["id"],m["revision"])).fetchone()
        return bool(r and r[0]==sha)
    return any(r["actor"]!=direction.store.agent for r in direction._receipts(db,m))


def _blocker(db,direction,base,latest,active,owner,policy,now):
    if active is None or latest==active:
        return "no_pending_candidate"
    if latest["revision"]!=active["revision"]+1:
        return "direction_chain"
    scan=db.execute("SELECT attempted_at,state FROM project_direction_scans WHERE direction_id=?",(base["id"],)).fetchone()
    if not scan or scan[1]!="observed" or not 0<=now-scan[0]<=FRESH_SECONDS:
        return "scan_stale_or_conflict"
    preferred=choice(db,direction,latest)
    if preferred is None:
        return "two_distinct_proposals_required"
    sha=manifest_digest(latest)
    ps=proposals(db,direction,latest)
    if preferred["manifest_sha256"]==sha:
        return "preferred_candidate_waits_for_peer"
    local=next((p for p in ps if p["actor"]==direction.store.agent),None)
    if local is None or local["manifest_sha256"]!=sha:
        return "local_proposal_not_observed"
    if direction._receipts(db,latest):
        return "vote_already_observed"
    # Even a queued, expired or superseded vote is immutable in the
    # current schema. Never manufacture a second vote slot.
    if db.execute("""SELECT 1 FROM project_direction_outbox WHERE direction_id=? AND revision=?""",
        (base["id"],latest["revision"])).fetchone():
        return "vote_authority_already_recorded"
    if any(db.execute("SELECT 1 FROM "+table+" WHERE direction_id=? AND state='claimed'",(base["id"],)).fetchone()
            for table in ("project_direction_outbox","project_direction_proposal_outbox")):
        return "publication_uncertain"
    if db.execute("""SELECT 1 FROM project_direction_candidate_archive WHERE direction_id=? AND revision=?""",
        (base["id"],latest["revision"])).fetchone():
        return "candidate_already_replaced"
    return None


def view(direction,pid,*,owner,policy):
    with direction.kernel.transaction() as db:
        base,_,current=direction._read(db,pid,owner,policy)
        latest,active=direction._heads(db,base)
        preferred=choice(db,direction,latest) if latest!=active else None
        blocker=_blocker(db,direction,base,latest,active,owner,policy,int(direction.kernel.clock())) if current else "scope_changed"
        return dict(active_sha256=manifest_digest(active) if active else None,
            local_sha256=manifest_digest(latest),preferred=preferred,
            proposals=proposals(db,direction,latest) if latest!=active else [],
            blocker=blocker,can_resolve=blocker is None and direction.publish_enabled and direction.transport_connected,
            execution_authorized=False)


def resolve(direction,pid,local_sha,peer_eid,peer_sha,minutes,*,owner,policy,message_id):
    from project_direction_outbox import insert
    require(direction.publish_enabled and direction.transport_connected,"direction_publication_disabled")
    require(matches(local_sha,DIGEST_RE) and matches(peer_sha,DIGEST_RE)
        and type(minutes) is int and 1<=minutes<=60,"direction_resolve_limits")
    pid,peer_eid=ident(pid),ident(peer_eid)
    def apply(db,now):
        base,_,_=direction._read(db,pid,owner,policy,writable=True)
        latest,active=direction._heads(db,base)
        why=_blocker(db,direction,base,latest,active,owner,policy,now)
        require(why is None,why or "direction_conflict")
        p=choice(db,direction,latest)
        require(manifest_digest(latest)==local_sha and p["event_id"]==peer_eid
            and p["manifest_sha256"]==peer_sha and p["actor"]!=direction.store.agent,"direction_resolve_stale")
        m=p["manifest"]
        direction._route(m)
        row=db.execute("""SELECT body,sha,prepared_at FROM project_direction_revisions
            WHERE direction_id=? AND revision=?""",(latest["id"],latest["revision"])).fetchone()
        require(row is not None and row[1]==local_sha and decode(row[0])==latest,"direction_resolve_stale")
        db.execute("INSERT INTO project_direction_candidate_archive VALUES (?,?,?,?,?,?,?,?,?,?)",
            (latest["id"],latest["revision"],local_sha,row[0],row[2],now,peer_sha,peer_eid,owner,message_id))
        require(db.execute("""UPDATE project_direction_revisions SET body=?,sha=?,prepared_at=?
            WHERE direction_id=? AND revision=? AND sha=?""",(encode(m),peer_sha,now,m["id"],m["revision"],local_sha)).rowcount==1,
            "direction_resolve_cas")
        # The prior proposal outbox is retained with its original digest.
        # It was independently observed; reconcile via archived_manifest.
        return insert(db,direction,m,owner,policy,now,minutes)
    return direction.kernel.change(owner,policy,message_id,"shared_direction_resolve",
        dict(project_id=pid,local_sha256=local_sha,peer_event_id=peer_eid,peer_sha256=peer_sha,minutes=minutes),apply)


def command(direction,verb,arg,*,owner,policy,message_id):
    w=arg.split()
    if verb=="direction-conflict":
        require(len(w)==1,"direction_conflict_syntax")
        v=view(direction,w[0],owner=owner,policy=policy)
        lines=["Direction conflict · "+(v["blocker"] or "pre-vote selection eligible"),
            "Local SHA: "+v["local_sha256"]]
        if v["preferred"]:
            p=v["preferred"]
            lines.extend(["Preferred actor (protocol ordering): "+p["actor"],
                "Peer event: "+p["event_id"],"Preferred SHA: "+p["manifest_sha256"]])
        return "\n".join(lines)
    require(verb=="direction-resolve" and len(w)==5 and w[4].isascii() and w[4].isdigit()
        and len(w[4])<=2,"direction_resolve_syntax")
    eid=resolve(direction,*w[:4],int(w[4]),owner=owner,policy=policy,message_id=message_id)
    return "Unvoted candidate archived · exact peer candidate prepared · vote queued "+eid+" · agreement not observed"
