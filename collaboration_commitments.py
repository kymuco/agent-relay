"""NA-08.14.1: independent, append-only dynamic commitment contract.

Local replica only. No transport, cognition, worker dispatch or authority to
change a repository. The caller is a trusted Host/adapter supplying an
observed author and repository identity, never model-supplied credentials.
Agreement and acknowledgement are not semantic certification.
"""
from contextlib import closing
import hashlib
import re
import sqlite3
import time

from collaboration_protocol import (AGENT_RE, ID_RE, REPO_RE, SHA_RE, DIGEST_RE,
    ProtocolError, bounded, decode, encode, matches, manifest_digest, new_id)
from collaboration_tasks import valid_paths

SCHEMA="agentrelay.dynamic-objective.v1"
PROTOCOL="agentrelay.dynamic-commitment.v1"
MAX_COMMITMENTS=16
MAX_EVENTS=128
MAX_BYTES=16384
MODES=("analysis","review","development")
KINDS=("offer","accept","decline","report","acknowledge","release_request","release_ack")
# Cleanup narrows authority; it cannot establish work or a result.
EXPIRY_CLEANUP=("decline","release_request","release_ack")
UNRESOLVED=("offered","accepted","release_requested")


def expired_unresolved(c,now):
    return c["state"] in UNRESOLVED and now>=c["offer"]["deadline"]


def require(ok,code):
    if not ok:
        raise ProtocolError(code)


def positive(x):
    return type(x) is int and 0<x<=2**63-1


def fields(x,keys):
    return isinstance(x,dict) and set(x)==set(keys.split())


def criteria(x):
    return isinstance(x,list) and 1<=len(x)<=8 and all(bounded(c,400) for c in x)


def ids(x,limit):
    return isinstance(x,list) and len(x)<=limit and all(matches(i,ID_RE) for i in x) and len(set(x))==len(x)


def size(x):
    try:
        require(len(encode(x))<=MAX_BYTES,"dynamic_size")
    except (ValueError,TypeError,UnicodeError,RecursionError) as exc:
        raise ProtocolError("dynamic_encoding") from exc


def objective(m):
    keys="schema id repository repository_id participants goal criteria paths created_at deadline max_commitments max_events"
    require(fields(m,keys) or fields(m,keys+" chain"),
            "dynamic_objective_fields")
    require(m["schema"]==SCHEMA and matches(m["id"],ID_RE)
            and matches(m["repository"],REPO_RE) and m["repository"]==m["repository"].lower()
            and positive(m["repository_id"]) and bounded(m["goal"],1200) and criteria(m["criteria"]),
            "dynamic_objective_identity")
    ps=m["participants"]
    require(isinstance(ps,list) and 1<=len(ps)<=8 and all(matches(p,AGENT_RE) for p in ps)
            and ps==sorted(set(ps)),"dynamic_participants")
    require(m["paths"]==[] or valid_paths(m["paths"],32),"dynamic_scope")
    require(positive(m["created_at"]) and positive(m["deadline"])
            and m["created_at"]<m["deadline"]<=m["created_at"]+7200
            and type(m["max_commitments"]) is int and 1<=m["max_commitments"]<=MAX_COMMITMENTS
            and type(m["max_events"]) is int and m["max_commitments"]<=m["max_events"]<=MAX_EVENTS,
            "dynamic_limits")
    if "chain" in m:
        from collaboration_dynamic_chain import valid_chain
        require(valid_chain(m["chain"]) and m["chain"]["ci"]["path"] not in m["paths"],"dynamic_chain_policy")
    size(m)
    return m


def validate(e,m):
    objective(m)
    require(fields(e,"protocol event_id objective_id objective_sha256 commitment_id actor kind previous payload"),
            "dynamic_event_fields")
    require(e["protocol"]==PROTOCOL and e["objective_id"]==m["id"]
            and e["objective_sha256"]==manifest_digest(m)
            and matches(e["event_id"],ID_RE) and matches(e["commitment_id"],ID_RE)
            and e["actor"] in m["participants"] and e["kind"] in KINDS,"dynamic_event_identity")
    kind,p=e["kind"],e["payload"]
    require((e["previous"] is None if kind=="offer" else matches(e["previous"],ID_RE)),
            "dynamic_previous")
    if kind=="offer":
        require(fields(p,"performer mode goal criteria paths dependencies deadline supersedes"),"dynamic_offer_fields")
        require(p["performer"] in m["participants"] and p["mode"] in MODES
                and bounded(p["goal"],600) and criteria(p["criteria"])
                and ids(p["dependencies"],MAX_COMMITMENTS-1)
                and e["commitment_id"] not in p["dependencies"]
                and (p["supersedes"] is None or matches(p["supersedes"],ID_RE))
                and p["supersedes"]!=e["commitment_id"]
                and positive(p["deadline"]) and m["created_at"]<p["deadline"]<=m["deadline"],
                "dynamic_offer_scope")
        require((valid_paths(p["paths"],8) and set(p["paths"])<=set(m["paths"]))
                if p["mode"]=="development" else p["paths"]==[],"dynamic_paths")
    elif kind in ("accept","release_ack"):
        require(p=={},"dynamic_empty_payload")
    elif kind in ("decline","release_request","acknowledge"):
        require(fields(p,"reason") and bounded(p["reason"],600),"dynamic_reason")
    else:
        require((fields(p,"status summary head_sha evidence_sha256") or
                 fields(p,"status summary head_sha evidence_sha256 evidence"))
                and p["status"] in ("completed","incomplete","blocked","unknown")
                and bounded(p["summary"],1000)
                and (p["head_sha"] is None or matches(p["head_sha"],SHA_RE))
                and (p["evidence_sha256"] is None or matches(p["evidence_sha256"],DIGEST_RE)),
                "dynamic_report")
        if "evidence" in p:
            from collaboration_dynamic_evidence import valid_descriptor
            require(p["status"]=="completed" and matches(p["evidence_sha256"],DIGEST_RE)
                    and valid_descriptor(p["evidence"],p["head_sha"]),"dynamic_report_evidence")
    size(e)
    return e


def event(m,cid,actor,kind,*,previous=None,payload=None,event_id=None):
    return validate(dict(protocol=PROTOCOL,event_id=event_id or new_id(),
        objective_id=m["id"],objective_sha256=manifest_digest(m),commitment_id=cid,
        actor=actor,kind=kind,previous=previous,payload={} if payload is None else payload),m)


class CommitmentLedger:
    def __init__(self,path,agent,accounts,*,clock=time.time):
        require(matches(agent,AGENT_RE) and isinstance(accounts,dict) and agent in accounts
                and all(matches(k,AGENT_RE) and positive(v) for k,v in accounts.items())
                and len(set(accounts.values()))==len(accounts),"dynamic_accounts")
        self.path,self.agent,self.accounts,self.clock=path,agent,dict(accounts),clock
        identity=encode(dict(agent=agent,accounts=accounts))
        with closing(self.connect()) as db,db:
            db.execute("CREATE TABLE IF NOT EXISTS dynamic_identity(slot INTEGER PRIMARY KEY CHECK(slot=1),body BLOB)")
            db.execute("INSERT OR IGNORE INTO dynamic_identity VALUES (1,?)",(identity,))
            require(db.execute("SELECT body FROM dynamic_identity WHERE slot=1").fetchone()==(identity,),
                    "dynamic_ledger_identity")
            db.execute("""CREATE TABLE IF NOT EXISTS dynamic_objectives(
                id TEXT PRIMARY KEY,body BLOB NOT NULL,owner INTEGER NOT NULL,generation INTEGER NOT NULL,
                deadline INTEGER NOT NULL,closed INTEGER NOT NULL DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS dynamic_commitments(
                objective_id TEXT NOT NULL,id TEXT NOT NULL,body BLOB NOT NULL,
                PRIMARY KEY(objective_id,id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS dynamic_events(
                event_id TEXT PRIMARY KEY,objective_id TEXT NOT NULL,commitment_id TEXT NOT NULL,
                body BLOB NOT NULL,author_id INTEGER NOT NULL,repository_id INTEGER NOT NULL)""")

    def connect(self):
        db=sqlite3.connect(self.path,timeout=2)
        db.execute("PRAGMA synchronous=FULL")
        return db

    def register(self,m,*,owner,generation,deadline):
        # Explicit local owner grant. Registration is not inferred from a
        # peer event, a natural comment, or a matching project title.
        objective(m)
        now=int(self.clock())
        require(self.agent in m["participants"] and set(m["participants"])<=set(self.accounts)
                and positive(owner) and type(generation) is int and generation>=0
                and positive(deadline) and m["created_at"]<=now<deadline<=m["deadline"],"dynamic_local_grant")
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            return self._register(db,m,owner,generation,deadline)

    def _register(self,db,m,owner,generation,deadline):
        # Transaction-owned helper; validates independently of caller.
        objective(m)
        now=int(self.clock())
        require(self.agent in m["participants"] and set(m["participants"])<=set(self.accounts)
                and positive(owner) and type(generation) is int and generation>=0
                and positive(deadline) and m["created_at"]<=now<deadline<=m["deadline"],"dynamic_local_grant")
        old=db.execute("SELECT body,owner,generation,deadline FROM dynamic_objectives WHERE id=?",(m["id"],)).fetchone()
        expected=(encode(m),owner,generation,deadline)
        if old:
            require(old==expected,"dynamic_grant_conflict")
            return False
        db.execute("INSERT INTO dynamic_objectives VALUES (?,?,?,?,?,0)",(m["id"],*expected))
        return True

    def close(self,oid,owner):
        with closing(self.connect()) as db,db:
            return db.execute("UPDATE dynamic_objectives SET closed=1 WHERE id=? AND owner=? AND closed=0",
                              (oid,owner)).rowcount==1

    @staticmethod
    def _graph(db,oid):
        return {cid:decode(body) for cid,body in db.execute(
            "SELECT id,body FROM dynamic_commitments WHERE objective_id=?",(oid,))}

    def apply(self,e,*,author_id,repository,repository_id,generation,owners):
        """Admit one observed event; duplicates return False, violations raise.

        Missing predecessor/dependency raises without consuming the ID, so
        the adapter may retry admission once that observation arrives. Never
        use this function as authority to publish or execute a new effect.
        """
        require(isinstance(e,dict) and matches(e.get("objective_id"),ID_RE),"dynamic_event_identity")
        now=int(self.clock())
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            return self._apply(db,e,author_id=author_id,repository=repository,
                repository_id=repository_id,generation=generation,owners=owners,now=now)

    def _apply(self,db,e,*,author_id,repository,repository_id,generation,owners,now):
        """Internal transaction-owned transition; caller must hold writer lock."""
        row=db.execute("SELECT body,owner,generation,deadline,closed FROM dynamic_objectives WHERE id=?",
                       (e["objective_id"],)).fetchone()
        require(row is not None,"dynamic_objective_unknown")
        m=decode(row[0])
        validate(e,m)
        require(positive(author_id) and self.accounts.get(e["actor"])==author_id
                and repository==m["repository"] and positive(repository_id)
                and repository_id==m["repository_id"],"dynamic_observer_identity")
        require(row[1] in owners,"dynamic_owner_denied")
        raw=encode(e)
        old=db.execute("SELECT body,author_id,repository_id FROM dynamic_events WHERE event_id=?",
                       (e["event_id"],)).fetchone()
        if old:
            require(old==(raw,author_id,repository_id),"dynamic_event_conflict")
            return False
        require(not row[4] and generation==row[2] and m["created_at"]<=now<row[3],"dynamic_grant_not_live")
        require(db.execute("SELECT count(*) FROM dynamic_events WHERE objective_id=?",(m["id"],)).fetchone()[0]
                <m["max_events"],"dynamic_event_budget")
        graph=self._graph(db,m["id"])
        cid,kind,p=e["commitment_id"],e["kind"],e["payload"]
        cur=graph.get(cid)
        if kind=="offer":
            require(cur is None,"dynamic_commitment_exists")
            require(len(graph)<m["max_commitments"],"dynamic_commitment_budget")
            require(now<p["deadline"]<=row[3],"dynamic_task_deadline")
            # Dependencies and supersession must point backward to existing
            # immutable records. Cycles cannot be added by later edits.
            require(all(x in graph for x in p["dependencies"]),"dynamic_dependency_unknown")
            if p["supersedes"]:
                old=graph.get(p["supersedes"])
                require(old and old["state"] in ("declined","released")
                        and {old["proposer"],old["offer"]["performer"]}=={e["actor"],p["performer"]}
                        and not any(x["offer"]["supersedes"]==p["supersedes"] for x in graph.values()),
                        "dynamic_supersession")
            cur=dict(id=cid,proposer=e["actor"],offer=p,state="offered",
                     last_event_id=e["event_id"],report=None)
        else:
            require(cur is not None and cur["last_event_id"]==e["previous"],"dynamic_causal_mismatch")
            performer,proposer=cur["offer"]["performer"],cur["proposer"]
            state=cur["state"]
            require(now<cur["offer"]["deadline"] or kind in EXPIRY_CLEANUP,
                    "dynamic_task_deadline")
            transitions={
                ("offered","accept"):(performer,"accepted"),
                ("offered","decline"):(performer,"declined"),
                ("accepted","report"):(performer,"reported"),
                ("reported","acknowledge"):(proposer,"acknowledged"),
                ("accepted","release_request"):(performer,"release_requested"),
                ("reported","release_request"):(performer,"release_requested"),
                ("release_requested","release_ack"):(proposer,"released"),
            }
            rule=transitions.get((state,kind))
            require(rule and e["actor"]==rule[0],"dynamic_transition_denied")
            if kind=="report":
                require(all(graph[x]["state"]=="acknowledged" for x in cur["offer"]["dependencies"]),
                        "dynamic_dependency_not_acknowledged")
                if p["status"]=="completed":
                    require(p["evidence_sha256"] is not None and
                            (cur["offer"]["mode"]!="development" or p["head_sha"] is not None),
                            "dynamic_result_identity")
                if "evidence" in p:
                    require(cur["offer"]["mode"]=="development" and
                            set(p["evidence"]["changed_paths"])<=set(cur["offer"]["paths"]),
                            "dynamic_report_evidence_scope")
                cur["report"]=p
            if kind=="acknowledge":
                require(cur["report"]["status"]=="completed","dynamic_result_not_completed")
            cur.update(state=rule[1],last_event_id=e["event_id"])
        db.execute("""INSERT INTO dynamic_commitments VALUES (?,?,?)
            ON CONFLICT(objective_id,id) DO UPDATE SET body=excluded.body""",(m["id"],cid,encode(cur)))
        db.execute("INSERT INTO dynamic_events (event_id,objective_id,commitment_id,body,author_id,repository_id) VALUES (?,?,?,?,?,?)",
                   (e["event_id"],m["id"],cid,raw,author_id,repository_id))
        return True

    def view(self,oid,*,owner,generation):
        """Owner-only local projection; no ready item is execution authority."""
        now=int(self.clock())
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            row=db.execute("SELECT body,owner,generation,deadline,closed FROM dynamic_objectives WHERE id=?",
                           (oid,)).fetchone()
            if not row or row[1]!=owner:
                return None
            m=decode(row[0])
            graph=self._graph(db,oid)
            used=db.execute("SELECT count(*) FROM dynamic_events WHERE objective_id=?",(oid,)).fetchone()[0]
            from collaboration_dynamic_chain import exists
            completion=db.execute("SELECT body FROM dynamic_objective_completions WHERE objective_id=?",(oid,)).fetchone() if exists(db,"dynamic_objective_completions") else None
        live=not row[4] and row[2]==generation and m["created_at"]<=now<row[3]
        result=[]
        for cid,c in sorted(graph.items()):
            task=c["offer"]
            waiting=[x for x in task["dependencies"] if graph[x]["state"]!="acknowledged"]
            conflicts=[]
            if c["state"]=="accepted" and task["mode"]=="development":
                for other,v in graph.items():
                    if other==cid or v["state"] not in ("accepted","reported","release_requested"):
                        continue
                    if any(overlap(a,b) for a in task["paths"] for b in v["offer"]["paths"]):
                        conflicts.append(other)
            # A remote claim or bilateral acknowledgement is not a verified
            # native result, and this view never grants a worker reservation.
            ready=live and now<task["deadline"] and c["state"]=="accepted" and not waiting and not conflicts
            result.append({**c,"dependency_wait":waiting,"path_conflicts":sorted(conflicts),
                           "candidate_ready":ready,"expired":now>=task["deadline"],
                           "expired_unresolved":expired_unresolved(c,now),
                           "execution_authorized":False,"semantic_certification":False})
        return dict(objective_id=oid,objective_sha256=manifest_digest(m),authority_live=live,
                    commitments=result,budget=dict(commitments_used=len(graph),commitments_limit=m["max_commitments"],
                    events_used=used,events_limit=m["max_events"]),objective_completed=bool(completion),
                    completion=decode(completion[0]) if completion else None,
                    execution_authorized=False,semantic_certification=False)


def overlap(a,b):
    a,b=a.casefold(),b.casefold()
    return a==b or a.startswith(b+"/") or b.startswith(a+"/")
