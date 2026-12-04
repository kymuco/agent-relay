"""NA-08.15.1 — durable fair selection of independent dynamic objectives.

One serial collaboration lane. Selection is a scheduling observation, not
authority to execute, publish, or spend a model turn. No priority inference.
"""
from contextlib import closing
from collaboration_protocol import decode,encode
from collaboration_commitments import require,overlap

MAX_ACTIVE=4
MAX_SKIP=6
URGENT_SECONDS=180


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS dynamic_attention(
        objective_id TEXT PRIMARY KEY,last_slot INTEGER NOT NULL,
        selected_at INTEGER NOT NULL,visits INTEGER NOT NULL)""")
    # Separate additive table keeps old attention rows and schema readable.
    db.execute("""CREATE TABLE IF NOT EXISTS dynamic_attention_priority(
        objective_id TEXT PRIMARY KEY,slot INTEGER NOT NULL,reason TEXT NOT NULL,
        score INTEGER NOT NULL,peer_revision INTEGER NOT NULL)""")


def check_registration(db,m,routes,*,generation,now,multiple):
    others=[]
    for raw,route_raw in db.execute("""SELECT o.body,n.routes FROM dynamic_objectives o
        JOIN dynamic_negotiation n ON n.objective_id=o.id WHERE o.closed=0 AND o.generation=? AND o.deadline>?""",
        (generation,now)):
        other=decode(raw)
        if other["id"]==m["id"]:
            continue
        others.append(other)
        require(multiple,"dynamic_pilot_busy")
        if other["repository_id"]==m["repository_id"]:
            require(not set(routes).intersection(decode(route_raw)),"attention_route_overlap")
            require(not any(overlap(a,b) for a in m["paths"] for b in other["paths"]),
                    "attention_path_overlap")
            # Each objective's selected CI workflow is protected from
            # another locally authorized objective's write scope.
            for left,right in ((m,other),(other,m)):
                if "chain" in left:
                    require(not any(overlap(left["chain"]["ci"]["path"],p) for p in right["paths"]),
                            "attention_ci_overlap")
    require(len(others)<MAX_ACTIVE,"attention_objective_limit")


def exists(db,table):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone())


def peer_watermark(db,adapter,scope):
    """Cached authenticated-account observation hint, not a new trigger.

    Revision rowids are local to this DB. Observation can be partial and
    cannot authorize an action. Only configured other participants count.
    """
    m=scope["manifest"]
    peers=[adapter.store.accounts[x] for x in m["participants"] if x!=adapter.store.agent
           and x in adapter.store.accounts]
    if not peers:
        return 0
    routes=scope["routes"]
    placeholders=lambda xs:",".join("?" for _ in xs)
    sql=("SELECT coalesce(max(r.rowid),0) FROM natural_revisions r JOIN natural_objects o "
         "ON r.repo=o.repo AND r.kind=o.kind AND r.remote_id=o.remote_id "
         "WHERE o.repo=? AND o.number IN ("+placeholders(routes)+") "
         "AND o.author_id IN ("+placeholders(peers)+") AND o.kind='comment'")
    return db.execute(sql,(m["repository"],*routes,*peers)).fetchone()[0]


def readiness(adapter,db,scope,prior_revision,*,native=None):
    """Return bounded local scheduling hints. No network/model or effect.

    A queued effect, report, or peer event may still fail admission.
    Urgency affects only a positive readiness hint.
    """
    m=scope["manifest"]
    oid=m["id"]
    now=int(adapter.clock())
    if native is not None:
        require(native.github is adapter,"attention_native_bridge")
    watermark=peer_watermark(db,adapter,scope)
    counts=dict(db.execute("SELECT state,count(*) FROM dynamic_outbox WHERE objective_id=? AND state IN ('queued','claimed') GROUP BY state",(oid,)))
    from collaboration_dynamic_completion import frozen
    graph=adapter.neg.ledger._graph(db,oid)
    score,reason=0,"observe_idle"
    if counts.get("claimed"):
        score,reason=80,"reconcile_publication"
    elif counts.get("queued"):
        score,reason=90,"queued_publication"
    elif frozen(db,oid):
        # Do not infer a vote is coming from time alone.
        score,reason=(60,"new_peer_observation") if watermark>prior_revision else (0,"awaiting_completion")
    else:
        if native is not None and exists(db,"dynamic_launches") and exists(db,"dynamic_native_reports"):
            from collaboration_dynamic_reporting import source
            for cid, in db.execute("""SELECT l.commitment_id FROM dynamic_launches l
                WHERE l.objective_id=? AND l.state='observed' AND l.result IS NOT NULL AND NOT EXISTS
                (SELECT 1 FROM dynamic_native_reports r WHERE r.objective_id=l.objective_id AND r.commitment_id=l.commitment_id)""",(oid,)):
                if source(db,adapter.neg,scope,cid):
                    score,reason=95,"native_result_pending"
                    break
        if score<75 and adapter.source_review is not None and "chain" in m and exists(db,"dynamic_chain_acks"):
            from collaboration_dynamic_chain import assessment
            for c in graph.values():
                if c["state"]=="reported" and c["offer"]["deadline"]>now and not db.execute(
                        "SELECT 1 FROM dynamic_chain_acks WHERE objective_id=? AND commitment_id=?",(oid,c["id"])).fetchone() and assessment(
                        db,m,c,c["last_event_id"],adapter.neg):
                    score,reason=75,"review_awaiting_ci"
                    break
        if score<70 and native is not None and exists(db,"dynamic_work_grants") and not db.execute(
                "SELECT 1 FROM dynamic_launches WHERE state IN ('claimed','launched') AND result IS NULL").fetchone():
            grant=db.execute("SELECT launch_limit FROM dynamic_work_grants WHERE objective_id=?",(oid,)).fetchone()
            if grant and db.execute("SELECT count(*) FROM dynamic_launches WHERE objective_id=?",(oid,)).fetchone()[0]<grant[0]:
                from collaboration_dynamic_native import TAIL_SECONDS
                for cid,c in graph.items():
                    if (c["offer"]["deadline"]-now>=TAIL_SECONDS+60
                            and not db.execute("SELECT 1 FROM dynamic_launches WHERE objective_id=? AND commitment_id=?",(oid,cid)).fetchone()
                            and native._eligible(db,scope,c,graph)):
                        score,reason=70,"native_candidate"
                        break
        if score==0 and watermark>prior_revision:
            score,reason=60,"new_peer_observation"
        if score<65 and scope["used"]<scope["limit"]:
            for c in graph.values():
                if c["offer"]["deadline"]<=now or adapter.store.agent not in (c["proposer"],c["offer"]["performer"]):
                    continue
                eid=c["last_event_id"]
                row=db.execute("SELECT body FROM dynamic_events WHERE event_id=? AND objective_id=?",(eid,oid)).fetchone()
                if row and decode(row[0])["actor"]!=adapter.store.agent and not db.execute(
                        "SELECT 1 FROM dynamic_turns WHERE objective_id=? AND trigger=?",(oid,eid)).fetchone():
                    score,reason=65,"unconsumed_peer_event"
                    break
        if score==0 and scope["used"]<scope["limit"] and not db.execute(
                "SELECT 1 FROM dynamic_turns WHERE objective_id=? AND trigger='initial'",(oid,)).fetchone():
            score,reason=40,"initial_context"
        if score==0 and scope["used"]>=scope["limit"]:
            reason="budget_exhausted_observe"
    if score>0:
        # Only deadlines of live commitments involving this agent, plus
        # the objective deadline. No bonus for exhausted or idle states.
        deadlines=[scope["deadline"]]+[c["offer"]["deadline"] for c in graph.values()
                if c["state"] in ("offered","accepted","release_requested")
                and adapter.store.agent in (c["proposer"],c["offer"]["performer"])
                and c["offer"]["deadline"]>now]
        if min(deadlines)-now<=URGENT_SECONDS:
            score+=15
            reason+="+deadline"
    return score,reason,watermark


def select(adapter,generation,owners,*,native=None):
    with closing(adapter.store.connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        eligible=[]
        priority=getattr(adapter,"priority_attention",False)
        slot=db.execute("SELECT coalesce(max(last_slot),0)+1 FROM dynamic_attention").fetchone()[0]
        for (oid,) in db.execute("SELECT objective_id FROM dynamic_negotiation ORDER BY objective_id"):
            s=adapter.neg._scope(db,oid,generation,owners)
            if not s or s["manifest"]["repository"] not in adapter.store.repositories:
                continue
            row=db.execute("SELECT last_slot FROM dynamic_attention WHERE objective_id=?",(oid,)).fetchone()
            last=row[0] if row else 0
            previous=db.execute("SELECT peer_revision FROM dynamic_attention_priority WHERE objective_id=?",(oid,)).fetchone()
            score,reason,watermark=readiness(adapter,db,s,previous[0] if previous else 0,native=native) if priority else (0,"round_robin",0)
            # Newly admitted goals get a first observation. Once visited,
            # an overdue goal outranks all readiness/urgency scores.
            forced=last==0 or slot-last>MAX_SKIP
            key=(0,last,oid) if priority and forced else (1,-score,last,oid) if priority else (1,0,last,oid)
            if priority and forced:
                reason="first_observation" if last==0 else "fairness_deadline"
            eligible.append((key,oid,score,reason,watermark))
        if not eligible:
            return None
        _,oid,score,reason,watermark=min(eligible)
        db.execute("""INSERT INTO dynamic_attention VALUES (?,?,?,1)
            ON CONFLICT(objective_id) DO UPDATE SET last_slot=excluded.last_slot,
            selected_at=excluded.selected_at,visits=dynamic_attention.visits+1""",
            (oid,slot,int(adapter.clock())))
        db.execute("""INSERT INTO dynamic_attention_priority VALUES (?,?,?,?,?)
            ON CONFLICT(objective_id) DO UPDATE SET slot=excluded.slot,reason=excluded.reason,
            score=excluded.score,peer_revision=excluded.peer_revision""",(oid,slot,reason,score,watermark))
        return oid
