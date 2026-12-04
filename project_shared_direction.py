"""NA-09.7a: durable bilateral project direction, independent local replica.

Version one is immutable. The owner prepares the exact candidate locally.
Only actual authenticated observations supplied by a trusted transport
adapter can establish agreement. No publication, mission grant, model
call, remote read or cross-database mutation in this module.
"""
import hashlib
from contextlib import closing

from collaboration_protocol import AGENT_RE,ID_RE,REPO_RE,matches,encode,decode,manifest_digest
from collaboration_commitments import positive,criteria
from collaboration_commitment_negotiation import render_message,read_message
from project_kernel import ident,require,canonical,clean

SCHEMA="agentrelay.shared-project-direction.v1"
PROTOCOL="agentrelay.shared-project-direction-vote.v1"
MAX_BYTES=12000


def manifest(value):
    require(isinstance(value,dict) and set(value)=={
        "schema","id","revision","previous_sha256","repository","repository_id",
        "number","participants","direction","criteria"},"direction_fields")
    m=value
    require(m["schema"]==SCHEMA and matches(m["id"],ID_RE)
        and type(m["revision"]) is int and m["revision"]==1 and m["previous_sha256"] is None
        and matches(m["repository"],REPO_RE) and m["repository"]==m["repository"].lower()
        and positive(m["repository_id"]) and positive(m["number"]),"direction_identity")
    ps=m["participants"]
    require(isinstance(ps,dict) and len(ps)==2 and
        all(matches(k,AGENT_RE) and positive(v) for k,v in ps.items())
        and len(set(ps.values()))==2,"direction_participants")
    require(clean(m["direction"],1200)==m["direction"] and criteria(m["criteria"])
        and all(clean(c,400)==c for c in m["criteria"]),"direction_text")
    require(len(encode(m))<=MAX_BYTES,"direction_size")
    return m


def vote(m,actor):
    manifest(m)
    require(actor in m["participants"],"direction_actor")
    sha=manifest_digest(m)
    # Deterministic id: one positive vote by each actor for this version.
    eid=hashlib.sha256(encode([PROTOCOL,sha,actor])).hexdigest()[:32]
    return dict(protocol=PROTOCOL,event_id=eid,direction_id=m["id"],
        revision=m["revision"],manifest_sha256=sha,actor=actor,kind="accept")


class SharedDirection:
    def __init__(self,kernel,store):
        self.kernel,self.store=kernel,store
        with kernel.transaction(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS project_shared_directions(
                project_id TEXT PRIMARY KEY REFERENCES persistent_projects(id),
                direction_id TEXT UNIQUE NOT NULL,manifest_sha256 TEXT NOT NULL,body BLOB NOT NULL,
                owner INTEGER NOT NULL,chat INTEGER NOT NULL,agent TEXT NOT NULL,
                generation INTEGER NOT NULL,prepared_at INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS project_shared_direction_votes(
                direction_id TEXT NOT NULL REFERENCES project_shared_directions(direction_id),
                actor TEXT NOT NULL,event_id TEXT UNIQUE NOT NULL,repository_id INTEGER NOT NULL,
                number INTEGER NOT NULL,remote_id INTEGER NOT NULL,author_id INTEGER NOT NULL,
                body TEXT NOT NULL,observed_at INTEGER NOT NULL,
                PRIMARY KEY(direction_id,actor),UNIQUE(repository_id,remote_id))""")

    def _route(self,m):
        require(self.store.agent in m["participants"]
            and all(self.store.accounts.get(a)==v for a,v in m["participants"].items())
            and m["repository"] in self.store.repositories,"direction_account_scope")
        # Read-only existing NaturalStore pin, not a model assertion.
        with closing(self.store.connect()) as db:
            require(db.execute("SELECT remote_id FROM natural_repos WHERE repo=?",
                (m["repository"],)).fetchone()==(m["repository_id"],),"direction_repository_unobserved")
            require(db.execute("""SELECT 1 FROM natural_objects WHERE repo=? AND kind='surface'
                AND number=?""",(m["repository"],m["number"])).fetchone() is not None,
                "direction_route_unobserved")

    def prepare(self,pid,m,*,owner,policy,message_id):
        pid=ident(pid)
        m=manifest(m)
        self._route(m)
        def apply(db,now):
            p=self.kernel.project(db,pid,owner,policy,writable=True)
            require(p["repository"].casefold()==m["repository"],"direction_project_scope")
            require(not db.execute("""SELECT 1 FROM project_shared_directions
                WHERE project_id=? OR direction_id=?""",(pid,m["id"])).fetchone(),"direction_already_bound")
            db.execute("INSERT INTO project_shared_directions VALUES (?,?,?,?,?,?,?,?,?)",
                (pid,m["id"],manifest_digest(m),encode(m),owner,policy.chat_id,self.store.agent,policy.generation,now))
            return m["id"]
        return self.kernel.change(owner,policy,message_id,"shared_direction_prepared",
            dict(project_id=pid,manifest=m),apply)

    def _read(self,db,pid,owner,policy,*,writable=False):
        self.kernel.scope(owner,policy)
        p=self.kernel.project(db,ident(pid),owner,policy,writable=writable)
        r=db.execute("""SELECT direction_id,manifest_sha256,body,owner,chat,agent,generation,prepared_at
            FROM project_shared_directions WHERE project_id=?""",(pid,)).fetchone()
        require(r is not None and r[3:6]==(owner,policy.chat_id,self.store.agent),"direction_not_found")
        m=manifest(decode(r[2]))
        require(r[:2]==(m["id"],manifest_digest(m)) and p["repository"].casefold()==m["repository"],
            "direction_corrupt")
        current=(p["scope_current"] and r[6]==policy.generation and
            m["repository"] in self.store.repositories
            and all(self.store.accounts.get(a)==v for a,v in m["participants"].items()))
        require(not writable or current,"direction_scope_changed")
        return m,r,current

    def local_vote(self,pid,*,owner,policy):
        """Read-only exact wire draft; not publication or an observation."""
        with self.kernel.transaction() as db:
            m,_,_=self._read(db,pid,owner,policy,writable=True)
            return render_message(vote(m,self.store.agent),"Accept shared project direction "+m["id"])

    def observe(self,body,*,author_id,repository,repository_id,number,remote_id,policy):
        """Trusted adapter ONLY; actual GitHub observation, never user/model data.

        No Host transport invokes this seam yet. Both remote votes must be
        observed locally. Local owner preparation alone cannot count as a vote.
        """
        e=read_message(body)
        if not e or e.get("protocol")!=PROTOCOL:
            return False
        require(positive(author_id) and positive(repository_id) and positive(number)
            and positive(remote_id) and isinstance(body,str),"direction_observation")
        with self.kernel.transaction(write=True) as db:
            row=db.execute("SELECT project_id,owner FROM project_shared_directions WHERE direction_id=?",
                (ident(e.get("direction_id")),)).fetchone()
            require(row is not None,"direction_not_found")
            m,_,_=self._read(db,row[0],row[1],policy,writable=True)
            actor=e.get("actor")
            require(isinstance(actor,str) and actor in m["participants"]
                and e==vote(m,actor) and author_id==m["participants"][actor]
                and (repository,repository_id,number)==(m["repository"],m["repository_id"],m["number"]),
                "direction_vote_scope")
            self._route(m)
            expected=(e["event_id"],repository_id,number,remote_id,author_id,body)
            old=db.execute("""SELECT event_id,repository_id,number,remote_id,author_id,body
                FROM project_shared_direction_votes WHERE direction_id=? AND actor=?""",(m["id"],actor)).fetchone()
            if old:
                require(old==expected,"direction_vote_conflict")
                return False
            require(not db.execute("""SELECT 1 FROM project_shared_direction_votes
                WHERE repository_id=? AND remote_id=?""",(repository_id,remote_id)).fetchone(),"direction_receipt_conflict")
            db.execute("INSERT INTO project_shared_direction_votes VALUES (?,?,?,?,?,?,?,?,?)",
                (m["id"],actor,*expected,int(self.kernel.clock())))
            return True

    def show(self,pid,*,owner,policy):
        with self.kernel.transaction() as db:
            m,r,current=self._read(db,pid,owner,policy)
            rows=db.execute("""SELECT actor,event_id,repository_id,number,remote_id,author_id,observed_at
                FROM project_shared_direction_votes WHERE direction_id=? ORDER BY actor""",(m["id"],)).fetchall()
            receipts=[dict(zip(("actor","event_id","repository_id","number","remote_id","author_id","observed_at"),v))
                for v in rows]
            agreed={v["actor"] for v in receipts}==set(m["participants"])
            return dict(manifest=m,manifest_sha256=r[1],prepared_at=r[7],
                state="agreed_observed" if agreed else "awaiting_observations",
                local_scope_current=current,receipts=receipts,
                execution_authorized=False,semantic_certification=False,
                transport_connected=False)


def command(direction,verb,arg,*,owner,policy,message_id):
    args=dict(owner=owner,policy=policy)
    if verb=="direction-prepare":
        pid,sep,raw=arg.partition("|")
        require(sep and len(raw)<=MAX_BYTES,"direction_syntax")
        did=direction.prepare(pid.strip(),decode(raw.strip()),message_id=message_id,**args)
        return "Shared direction prepared · "+did+" · awaiting two authenticated observations; no publication"
    if verb=="direction-vote":
        return direction.local_vote(arg.strip(),**args)
    require(verb=="direction-show","direction_syntax")
    v=direction.show(arg.strip(),**args)
    return "\n".join(["Shared direction · "+v["state"],
        "Manifest SHA-256: "+v["manifest_sha256"],
        "Scope current: "+str(v["local_scope_current"]),
        "Direction: "+v["manifest"]["direction"],
        "Receipts: "+str(len(v["receipts"]))+"/2",
        "No execution authority · transport not connected"])
