"""NA-08.14.4b: two-party single-result completion pilot.

Agreement records a bounded workflow outcome, not semantic certification.
Both participants must independently obtain a matching Git delta and CI
observation and a positive local assessment. No merge or remote close.
"""
from contextlib import closing

from collaboration_protocol import encode,decode,manifest_digest,matches,ID_RE,SHA_RE,DIGEST_RE,new_id
from collaboration_commitments import require,positive
from collaboration_dynamic_chain import exists,root_report,receipt_event,valid_ci,ci_observation
from collaboration_dynamic_objective import available,parse
from collaboration_dynamic_review import ReadGit
from collaboration_dynamic_evidence import inspect_delta

PROTOCOL="agentrelay.dynamic-objective-vote.v1"


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS dynamic_completion_intents(
        objective_id TEXT PRIMARY KEY,event_id TEXT UNIQUE NOT NULL,local_basis BLOB NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS dynamic_completion_votes(
        objective_id TEXT NOT NULL,actor TEXT NOT NULL,event_id TEXT UNIQUE NOT NULL,
        body BLOB NOT NULL,PRIMARY KEY(objective_id,actor))""")
    db.execute("""CREATE TABLE IF NOT EXISTS dynamic_objective_completions(
        objective_id TEXT PRIMARY KEY,body BLOB NOT NULL)""")


def frozen(db,oid):
    return exists(db,"dynamic_completion_intents") and bool(db.execute(
        "SELECT 1 FROM dynamic_completion_intents WHERE objective_id=?",(oid,)).fetchone())


def is_vote(db,eid):
    return exists(db,"dynamic_completion_intents") and bool(db.execute(
        "SELECT 1 FROM dynamic_completion_intents WHERE event_id=?",(eid,)).fetchone())


def candidate(neg,db,scope,verified):
    m=scope["manifest"]
    if len(m["participants"])!=2 or "chain" not in m:
        return None
    v=available(neg,db,scope,verified,ignore_completion=True)
    if not v or len(v["reported_heads"])!=1 or not exists(db,"dynamic_objective_assessments"):
        return None
    graph=neg.ledger._graph(db,m["id"])
    done=[c for c in graph.values() if c["state"]=="acknowledged"]
    if len(done)!=1:
        return None
    c=done[0]
    if not root_report(m,c) or c["proposer"]==c["offer"]["performer"] or any(
        x["state"] not in ("declined","released") for x in graph.values() if x["id"]!=c["id"]):
        return None
    head=c["report"]["head_sha"]
    if v["reported_heads"]!=[head]:
        return None
    ack=receipt_event(db,m,c["id"],c["last_event_id"],"acknowledge")
    if not ack:
        return None
    report=receipt_event(db,m,c["id"],ack[0]["previous"],"report")
    if (not report or report[0]["payload"]!=c["report"] or report[1]!=ack[1]
            or ack[0]["actor"]!=c["proposer"] or report[0]["actor"]!=c["offer"]["performer"]
            or ack[2]!=neg.ledger.accounts[c["proposer"]] or report[2]!=neg.ledger.accounts[c["offer"]["performer"]]):
        return None
    key=manifest_digest(v)
    row=db.execute("""SELECT assessment FROM dynamic_objective_assessments
        WHERE objective_id=? AND checkpoint_sha256=? AND state='assessed'""",(m["id"],key)).fetchone()
    if not row or not row[0]:
        return None
    try:
        d=parse(row[0].decode("utf-8"),v)
    except (ValueError,TypeError,KeyError,UnicodeError):
        return None
    if d["recommendation"]!="stop_candidate":
        return None
    # Require every original criterion to reference a local positive
    # observation of THIS result, not an unrelated completed obligation.
    facts={f["id"]:f for f in v["facts"]}
    local_ids={f["id"] for f in facts.values() if f.get("commitment_id")==c["id"]
        and f.get("head_sha")==head and
        ((f["kind"]=="local_native_observation" and f["report_matches"])
         or f["kind"]=="local_verified_dependency_observation")}
    if not local_ids or any(not local_ids.intersection(x["references"]) for x in d["criteria"]):
        return None
    # All admitted commitment events must have matching authenticated
    # receipts. Sort by immutable event ID, not local ingestion order.
    rows=db.execute("""SELECT e.body,r.number,r.author_id,r.remote_id FROM dynamic_events e
        LEFT JOIN dynamic_receipts r ON r.event_id=e.event_id AND r.repository_id=?
        WHERE e.objective_id=? ORDER BY e.event_id""",(m["repository_id"],m["id"])).fetchall()
    history=[]
    for raw,number,author,rid in rows:
        e=decode(raw)
        if (not positive(rid) or number not in scope["routes"] or
                (m["repository_id"],number) not in verified or author!=neg.ledger.accounts.get(e["actor"])):
            return None
        history.append(dict(event=e,number=number,author_id=author,remote_id=rid))
    common=dict(objective_sha256=manifest_digest(m),history_sha256=manifest_digest(history),
                commitment_id=c["id"],report_event_id=report[0]["event_id"],
                ack_event_id=ack[0]["event_id"],head_sha=head,number=ack[1],
                report_sha256=manifest_digest(c["report"]),delta_sha256=c["report"]["evidence"]["delta_sha256"])
    return dict(common=common,assessment_sha256=manifest_digest(d),checkpoint_sha256=key,
                claim=dict(manifest=m,offer=c["offer"],report=c["report"]))


def vote(m,actor,basis,ci):
    return dict(protocol=PROTOCOL,event_id=new_id(),objective_id=m["id"],actor=actor,
        candidate=basis["common"],assessment_sha256=basis["assessment_sha256"],ci=ci)


def validate_vote(e,m):
    require(isinstance(e,dict) and set(e)=={"protocol","event_id","objective_id","actor","candidate","assessment_sha256","ci"}
            and e["protocol"]==PROTOCOL and e["objective_id"]==m["id"] and matches(e["event_id"],ID_RE)
            and e["actor"] in m["participants"] and len(m["participants"])==2 and "chain" in m
            and matches(e["assessment_sha256"],DIGEST_RE),"objective_vote_fields")
    c=e["candidate"]
    require(isinstance(c,dict) and set(c)=={"objective_sha256","history_sha256","commitment_id","report_event_id",
            "ack_event_id","head_sha","number","report_sha256","delta_sha256"}
        and c["objective_sha256"]==manifest_digest(m) and positive(c["number"])
        and all(matches(c[k],ID_RE) for k in ("commitment_id","report_event_id","ack_event_id"))
        and all(matches(c[k],DIGEST_RE) for k in ("history_sha256","report_sha256","delta_sha256"))
        and matches(c["head_sha"],SHA_RE) and valid_ci(m,c["head_sha"],e["ci"]),"objective_vote_candidate")
    return e


def body(e):
    from collaboration_commitment_negotiation import render_message
    return render_message(e,"I consider the original objective sufficiently supported by the available evidence "
        f"on commit `{e['candidate']['head_sha'][:12]}`. I independently checked the agreed-root delta "
        "and the selected CI job. This is my completion vote, not a guarantee of correctness or a merge.")


def observe(db,neg,scope,e,raw,number,author_id,remote_id):
    m=scope["manifest"]
    validate_vote(e,m)
    require(number==e["candidate"]["number"] and author_id==neg.ledger.accounts[e["actor"]]
            and raw==body(e),"objective_vote_identity")
    old=db.execute("SELECT number,author_id,body,event_id FROM dynamic_receipts WHERE repository_id=? AND remote_id=?",
                   (m["repository_id"],remote_id)).fetchone()
    if old:
        require(old==(number,author_id,raw,e["event_id"]),"objective_vote_receipt_conflict")
        return False
    require(not db.execute("SELECT 1 FROM dynamic_receipts WHERE event_id=?",(e["event_id"],)).fetchone()
            and not db.execute("SELECT 1 FROM dynamic_events WHERE event_id=?",(e["event_id"],)).fetchone(),
            "objective_vote_duplicate")
    require(not db.execute("SELECT 1 FROM dynamic_completion_votes WHERE objective_id=? AND actor=?",
                           (m["id"],e["actor"])).fetchone(),"objective_vote_equivocation")
    if e["actor"]==neg.ledger.agent:
        require(db.execute("SELECT number,body,state FROM dynamic_outbox WHERE id=? AND objective_id=?",
            (e["event_id"],m["id"])).fetchone()==(number,raw,"claimed") and is_vote(db,e["event_id"]),
            "objective_vote_unreserved")
    db.execute("INSERT INTO dynamic_completion_votes VALUES (?,?,?,?)",(m["id"],e["actor"],e["event_id"],encode(e)))
    db.execute("INSERT INTO dynamic_receipts VALUES (?,?,?,?,?,?)",
               (m["repository_id"],remote_id,number,author_id,raw,e["event_id"]))
    if e["actor"]==neg.ledger.agent:
        db.execute("UPDATE dynamic_outbox SET state='sent',receipt_id=? WHERE id=?",(remote_id,e["event_id"]))
    return True


def reservation(db,neg,scope,eid,number,raw,verified):
    from collaboration_commitment_negotiation import read_message
    row=db.execute("SELECT local_basis FROM dynamic_completion_intents WHERE event_id=? AND objective_id=?",
                   (eid,scope["manifest"]["id"])).fetchone()
    v=candidate(neg,db,scope,verified)
    e=read_message(raw)
    return bool(row and v and e and e["actor"]==neg.ledger.agent
        and validate_vote(e,scope["manifest"]) and decode(row[0])==dict(basis=v,ci=e["ci"])
        and e["candidate"]==v["common"] and e["assessment_sha256"]==v["assessment_sha256"]
        and number==v["common"]["number"] and raw==body(e))


def finalize(db,neg,scope,verified):
    m=scope["manifest"]
    v=candidate(neg,db,scope,verified)
    if not v:
        return False
    rows=db.execute("SELECT actor,event_id,body FROM dynamic_completion_votes WHERE objective_id=? ORDER BY actor",(m["id"],)).fetchall()
    if [r[0] for r in rows]!=m["participants"]:
        return False
    votes=[]
    for actor,eid,raw in rows:
        e=validate_vote(decode(raw),m)
        r=db.execute("SELECT number,author_id,remote_id,body FROM dynamic_receipts WHERE event_id=? AND repository_id=?",
                     (eid,m["repository_id"])).fetchone()
        if (e["actor"]!=actor or e["event_id"]!=eid or e["candidate"]!=v["common"]
                or not r or r[0]!=v["common"]["number"] or r[1]!=neg.ledger.accounts[actor]
                or not positive(r[2]) or r[3]!=body(e)):
            return False
        if actor==neg.ledger.agent:
            own=db.execute("SELECT local_basis FROM dynamic_completion_intents WHERE objective_id=? AND event_id=?",
                           (m["id"],eid)).fetchone()
            if (not own or decode(own[0])!=dict(basis=v,ci=e["ci"])
                    or e["assessment_sha256"]!=v["assessment_sha256"]
                    or db.execute("SELECT state,receipt_id FROM dynamic_outbox WHERE id=?",(eid,)).fetchone()!=("sent",r[2])):
                return False
        votes.append(dict(vote=e,remote_id=r[2]))
    if votes[0]["vote"]["ci"]!=votes[1]["vote"]["ci"]:
        return False
    record=dict(schema="agentrelay.dynamic-objective-completion.v1",objective_id=m["id"],
        candidate=v["common"],votes=votes,agreement=True,semantic_certification=False,
        merge_authorized=False,execution_authorized=False)
    record["completion_sha256"]=manifest_digest(record)
    db.execute("INSERT INTO dynamic_objective_completions VALUES (?,?)",(m["id"],encode(record)))
    db.execute("UPDATE dynamic_objectives SET closed=1 WHERE id=? AND closed=0",(m["id"],))
    return True


class Completion:
    def __init__(self,adapter):
        self.adapter,self.neg,self.store=adapter,adapter.neg,adapter.store

    def tick(self,control,*,generation,owners,verified,permitted):
        # Serial collaboration lane. At most one independent GET sequence
        # per poll; no model turn or additional publication retry.
        def check():
            with closing(self.store.connect()) as db,db:
                db.execute("BEGIN IMMEDIATE")
                for (oid,) in db.execute("SELECT objective_id FROM dynamic_negotiation ORDER BY objective_id").fetchall():
                    s=self.neg._scope(db,oid,generation,owners)
                    if not s or s["manifest"]["repository"] not in self.store.repositories:
                        continue
                    if finalize(db,self.neg,s,verified):
                        return ("completed",None)
                    if frozen(db,oid):
                        continue
                    v=candidate(self.neg,db,s,verified)
                    if v:
                        return ("candidate",v)
            return ("idle",None)
        result=control.admit(generation,check) if permitted() else None
        if not result or result[0]!="candidate":
            return bool(result and result[0]=="completed")
        v=result[1]
        m=v["claim"]["manifest"]
        try:
            repo=self.adapter.identity(m,permitted)
            git=ReadGit(self.adapter,repo,permitted)
            head=v["common"]["head_sha"]
            tree,parents=git.commit(head)
            delta=inspect_delta(git,v["claim"],tree,parents,git.tree(tree))
            if not delta or delta["state"]!="matched_declared_parent":
                return False
            ci=ci_observation(self.adapter,m,head,permitted)
            if not ci:
                return False
        except (OSError,ValueError,TypeError,KeyError,AttributeError):
            return False
        def save():
            with closing(self.store.connect()) as db,db:
                db.execute("BEGIN IMMEDIATE")
                s=self.neg._scope(db,m["id"],generation,owners)
                if (not s or frozen(db,m["id"]) or candidate(self.neg,db,s,verified)!=v
                        or m["repository"] not in self.store.repositories
                        or f'{m["repository"]}#{v["common"]["number"]}' in self.adapter.legacy_routes):
                    return False
                e=validate_vote(vote(m,self.store.agent,v,ci),m)
                db.execute("INSERT INTO dynamic_completion_intents VALUES (?,?,?)",
                           (m["id"],e["event_id"],encode(dict(basis=v,ci=ci))))
                db.execute("INSERT INTO dynamic_outbox VALUES (?,?,?,?,?,'queued',NULL)",
                           (e["event_id"],m["id"],new_id(),e["candidate"]["number"],body(e)))
                return True
        return bool(permitted() and control.admit(generation,save))
