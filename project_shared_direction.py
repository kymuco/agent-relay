"""NA-09.7a: durable bilateral project direction, independent local replica.

Version one is immutable. The owner prepares the exact candidate locally.
Only actual authenticated observations supplied by a trusted transport
adapter can establish agreement. No publication, mission grant, model
call, remote read or cross-database mutation in this module.
"""
import hashlib
from contextlib import closing

from collaboration_protocol import AGENT_RE,ID_RE,REPO_RE,DIGEST_RE,matches,encode,decode,manifest_digest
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
        and type(m["revision"]) is int and 1<=m["revision"]<=32
        and (m["previous_sha256"] is None if m["revision"]==1 else matches(m["previous_sha256"],DIGEST_RE))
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
    def __init__(self,kernel,store,*,transport_connected=False,publish_enabled=False):
        self.kernel,self.store=kernel,store
        self.transport_connected=transport_connected
        self.publish_enabled=publish_enabled
        self.cognition=None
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
            db.execute("""CREATE TABLE IF NOT EXISTS project_direction_revisions(
                direction_id TEXT NOT NULL REFERENCES project_shared_directions(direction_id),
                revision INTEGER NOT NULL,body BLOB NOT NULL,sha TEXT NOT NULL,prepared_at INTEGER NOT NULL,
                PRIMARY KEY(direction_id,revision))""")
            db.execute("""CREATE TABLE IF NOT EXISTS project_direction_revision_votes(
                direction_id TEXT NOT NULL,revision INTEGER NOT NULL,actor TEXT NOT NULL,
                event_id TEXT UNIQUE NOT NULL,repository_id INTEGER NOT NULL,number INTEGER NOT NULL,
                remote_id INTEGER NOT NULL,author_id INTEGER NOT NULL,body TEXT NOT NULL,observed_at INTEGER NOT NULL,
                PRIMARY KEY(direction_id,revision,actor),UNIQUE(repository_id,remote_id),
                FOREIGN KEY(direction_id,revision) REFERENCES project_direction_revisions(direction_id,revision))""")
            db.execute("""CREATE TABLE IF NOT EXISTS project_direction_scans(
                direction_id TEXT PRIMARY KEY REFERENCES project_shared_directions(direction_id),
                attempted_at INTEGER NOT NULL,state TEXT NOT NULL)""")
            from project_direction_outbox import initialize
            initialize(db)
            from project_direction_proposals import initialize as initialize_proposals
            initialize_proposals(db)
            from project_direction_conflicts import initialize as initialize_conflicts
            initialize_conflicts(db)
            from project_commitment_mapping import initialize as initialize_mapping
            initialize_mapping(db)
            from project_commitment_execution import initialize as initialize_execution
            initialize_execution(db)
            from project_distributed_activity import initialize as initialize_activity
            initialize_activity(db)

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
        require(m['revision']==1,'direction_initial_revision')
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

    @staticmethod
    def _revision(db,base,rev):
        if rev==1:
            return base
        r=db.execute("SELECT body,sha FROM project_direction_revisions WHERE direction_id=? AND revision=?",
            (base["id"],rev)).fetchone()
        require(r is not None,"direction_revision_unknown")
        m=manifest(decode(r[0]))
        require(m["revision"]==rev and manifest_digest(m)==r[1],"direction_corrupt")
        return m

    @staticmethod
    def _receipts(db,m):
        sql="""SELECT actor,event_id,repository_id,number,remote_id,author_id,observed_at
            FROM project_shared_direction_votes WHERE direction_id=? ORDER BY actor"""
        args=(m["id"],)
        if m["revision"]>1:
            sql=sql.replace("project_shared_direction_votes","project_direction_revision_votes").replace(
                "WHERE direction_id=?","WHERE direction_id=? AND revision=?")
            args+=(m["revision"],)
        return [dict(zip(("actor","event_id","repository_id","number","remote_id","author_id","observed_at"),r))
            for r in db.execute(sql,args)]

    def _heads(self,db,base):
        latest=db.execute("SELECT coalesce(max(revision),1) FROM project_direction_revisions WHERE direction_id=?",
            (base["id"],)).fetchone()[0]
        active=None
        for rev in range(1,latest+1):
            m=self._revision(db,base,rev)
            if rev>1:
                require(active is not None and m["previous_sha256"]==manifest_digest(active)
                    and all(m[k]==base[k] for k in ("id","repository","repository_id","number","participants")),
                    "direction_chain")
            if {r["actor"] for r in self._receipts(db,m)}==set(m["participants"]):
                active=m
            else:
                require(rev==latest,"direction_chain")
        return self._revision(db,base,latest),active

    def revise(self,pid,m,*,owner,policy,message_id):
        pid=ident(pid)
        m=manifest(m)
        require(m["revision"]>1,"direction_revision")
        def apply(db,now):
            base,_,_=self._read(db,pid,owner,policy,writable=True)
            latest,active=self._heads(db,base)
            require(active==latest and active is not None and m["revision"]==latest["revision"]+1
                and m["previous_sha256"]==manifest_digest(active),"direction_revision_stale")
            require(all(m[k]==base[k] for k in ("id","repository","repository_id","number","participants")),
                "direction_revision_scope")
            require(any(m[k]!=active[k] for k in ("direction","criteria")),"direction_revision_no_change")
            self._route(m)
            db.execute("INSERT INTO project_direction_revisions VALUES (?,?,?,?,?)",
                (m["id"],m["revision"],encode(m),manifest_digest(m),now))
            return manifest_digest(m)
        return self.kernel.change(owner,policy,message_id,"shared_direction_revised",
            dict(project_id=pid,manifest=m),apply)

    def local_vote(self,pid,*,owner,policy):
        with self.kernel.transaction() as db:
            base,_,_=self._read(db,pid,owner,policy,writable=True)
            m,_=self._heads(db,base)
            from project_direction_conflicts import vote_allowed
            require(vote_allowed(db,self,m),"direction_conflict_vote_blocked")
            return render_message(vote(m,self.store.agent),"Accept shared project direction "+m["id"]+" rev "+str(m["revision"]))

    def _observe(self,db,e,body,*,author_id,repository,repository_id,number,remote_id,policy):
        row=db.execute("SELECT project_id,owner FROM project_shared_directions WHERE direction_id=?",
            (ident(e.get("direction_id")),)).fetchone()
        require(row is not None,"direction_not_found")
        base,_,_=self._read(db,row[0],row[1],policy,writable=True)
        rev=e.get("revision")
        require(type(rev) is int and 1<=rev<=32,"direction_revision")
        m=self._revision(db,base,rev)
        actor=e.get("actor")
        require(isinstance(actor,str) and actor in m["participants"]
            and e==vote(m,actor) and author_id==m["participants"][actor]
            and (repository,repository_id,number)==(m["repository"],m["repository_id"],m["number"]),
            "direction_vote_scope")
        self._route(m)
        expected=(e["event_id"],repository_id,number,remote_id,author_id,body)
        table="project_shared_direction_votes" if rev==1 else "project_direction_revision_votes"
        keys=(m["id"],actor) if rev==1 else (m["id"],rev,actor)
        where="direction_id=? AND actor=?" if rev==1 else "direction_id=? AND revision=? AND actor=?"
        old=db.execute("SELECT event_id,repository_id,number,remote_id,author_id,body FROM "+table+" WHERE "+where,keys).fetchone()
        if old:
            require(old==expected,"direction_vote_conflict")
            return False
        for tab in ("project_shared_direction_votes","project_direction_revision_votes"):
            require(not db.execute("SELECT 1 FROM "+tab+" WHERE repository_id=? AND remote_id=?",
                (repository_id,remote_id)).fetchone(),"direction_receipt_conflict")
        vals=keys+expected+(int(self.kernel.clock()),)
        db.execute("INSERT INTO "+table+" VALUES ("+",".join("?" for _ in vals)+")",vals)
        return True

    def observe(self,body,*,author_id,repository,repository_id,number,remote_id,policy):
        e=read_message(body)
        if not e or e.get("protocol")!=PROTOCOL:
            return False
        require(all(positive(x) for x in (author_id,repository_id,number,remote_id)),"direction_observation")
        with self.kernel.transaction(write=True) as db:
            return self._observe(db,e,body,author_id=author_id,repository=repository,
                repository_id=repository_id,number=number,remote_id=remote_id,policy=policy)

    def next_scan(self,policy):
        with self.kernel.transaction() as db:
            rows=db.execute("""SELECT d.project_id,d.owner FROM project_shared_directions d
                LEFT JOIN project_direction_scans s ON s.direction_id=d.direction_id
                WHERE d.chat=? AND d.generation=? ORDER BY coalesce(s.attempted_at,-1),d.project_id""",
                (policy.chat_id,policy.generation)).fetchall()
            for pid,owner in rows:
                if owner not in policy.owners:
                    continue
                m,_,current=self._read(db,pid,owner,policy)
                if current:
                    return pid,owner,m
        return None

    def scan_failure(self,pid,owner,policy,state):
        require(state in ("incomplete","conflict","unavailable"),"direction_scan_state")
        with self.kernel.transaction(write=True) as db:
            m,_,_=self._read(db,pid,owner,policy,writable=True)
            db.execute("INSERT OR REPLACE INTO project_direction_scans VALUES (?,?,?)",
                (m["id"],int(self.kernel.clock()),state))

    def observe_scan(self,pid,owner,rows,policy,*,reserve=False):
        """All receipts reconciled before admitting any new vote. No partial scan."""
        with self.kernel.transaction(write=True) as db:
            base,_,_=self._read(db,pid,owner,policy,writable=True)
            latest,_=self._heads(db,base)
            self._route(base)
            actual={r["remote_id"]:(r["author_id"],r["body"]) for r in rows}
            require(len(actual)==len(rows),"direction_scan_duplicate")
            for tab in ("project_shared_direction_votes","project_direction_revision_votes"):
                for remote,author,body in db.execute("SELECT remote_id,author_id,body FROM "+tab+
                    " WHERE direction_id=?",(base["id"],)):
                    require(actual.get(remote)==(author,body),"direction_receipt_changed")
            from project_direction_proposals import observe_proposals
            for r in sorted(rows,key=lambda r:r["remote_id"]):
                if r["author_id"] not in base["participants"].values():
                    continue
                e=read_message(r["body"])
                if not e or e.get("protocol")!=PROTOCOL or e.get("direction_id")!=base["id"]:
                    continue
                # Future proposals not locally prepared are not admitted.
                rev=e.get("revision")
                require(type(rev) is int and 1<=rev<=32,"direction_revision")
                if rev>latest["revision"]:
                    continue
                self._observe(db,e,r["body"],author_id=r["author_id"],repository=base["repository"],
                    repository_id=base["repository_id"],number=base["number"],remote_id=r["remote_id"],policy=policy)
            observe_proposals(db,self,base,rows,actual)
            db.execute("INSERT OR REPLACE INTO project_direction_scans VALUES (?,?,'observed')",
                (base["id"],int(self.kernel.clock())))
            from project_direction_outbox import reconcile,claim
            reconcile(db,self,base,actual)
            reconcile(db,self,base,actual,"proposal")
            if reserve and self.publish_enabled:
                return claim(db,self,base,latest,owner,policy,"proposal") or claim(db,self,base,latest,owner,policy)
            return None

    def show(self,pid,*,owner,policy):
        with self.kernel.transaction() as db:
            base,r,current=self._read(db,pid,owner,policy)
            m,active=self._heads(db,base)
            receipts=self._receipts(db,m)
            scan=db.execute("SELECT attempted_at,state FROM project_direction_scans WHERE direction_id=?",(m["id"],)).fetchone()
            agreed=active==m
            return dict(manifest=m,manifest_sha256=manifest_digest(m),prepared_at=r[7],
                state="agreed_observed" if agreed else "awaiting_observations",
                active_manifest=active,active_sha256=manifest_digest(active) if active else None,
                scan_state=scan[1] if scan else "not_observed",
                local_scope_current=current,receipts=receipts,
                execution_authorized=False,semantic_certification=False,
                transport_connected=self.transport_connected,
                publication=__import__("project_direction_outbox").status(db,m,self.store.agent),
                proposal_publication=__import__("project_direction_outbox").status(db,m,self.store.agent,"proposal"))


def command(direction,verb,arg,*,owner,policy,message_id):
    args=dict(owner=owner,policy=policy)
    if verb in ("direction-prepare","direction-revise"):
        pid,sep,raw=arg.partition("|")
        require(sep and len(raw)<=MAX_BYTES,"direction_syntax")
        operation=direction.prepare if verb=="direction-prepare" else direction.revise
        did=operation(pid.strip(),decode(raw.strip()),message_id=message_id,**args)
        return "Shared direction prepared · "+did+" · awaiting two authenticated observations; no publication"
    if verb in ("direction-activity","direction-activity-stop","direction-activity-show"):
        from project_distributed_activity import command as activity_command
        return activity_command(direction,verb,arg,owner=owner,policy=policy,message_id=message_id)
    if verb in ("direction-execute","direction-execution"):
        from project_commitment_execution import command as execution_command
        return execution_command(direction,verb,arg,owner=owner,policy=policy,message_id=message_id)
    if verb in ("direction-map","direction-mappings","direction-mapping"):
        from project_commitment_mapping import command as mapping_command
        return mapping_command(direction,verb,arg,owner=owner,policy=policy,message_id=message_id)
    if verb in ("direction-conflict","direction-resolve"):
        from project_direction_conflicts import command as conflict_command
        return conflict_command(direction,verb,arg,owner=owner,policy=policy,message_id=message_id)
    if verb in ("direction-negotiate","direction-negotiate-counter","direction-negotiate-stop","direction-negotiation"):
        require(direction.cognition is not None,"direction_cognition_disabled")
        from project_direction_cognition import command as cognition_command
        return cognition_command(direction.cognition,verb,arg,owner=owner,policy=policy,message_id=message_id)
    if verb in ("direction-proposals","direction-proposal","direction-adopt"):
        from project_direction_proposals import command as proposal_command
        return proposal_command(direction,verb,arg,owner=owner,policy=policy,message_id=message_id)
    if verb in ("direction-publish","direction-propose"):
        from project_direction_outbox import queue
        words=arg.split()
        require(len(words)==3 and words[2].isascii() and words[2].isdigit() and len(words[2])<=2,
            "direction_publish_syntax")
        kind="proposal" if verb=="direction-propose" else "vote"
        eid=queue(direction,words[0],words[1],int(words[2]),message_id=message_id,kind=kind,**args)
        return "Direction "+kind+" queued · "+eid+" · publication and agreement not yet observed"
    if verb=="direction-vote":
        return direction.local_vote(arg.strip(),**args)
    require(verb=="direction-show","direction_syntax")
    v=direction.show(arg.strip(),**args)
    return "\n".join(["Shared direction · "+v["state"],
        "Manifest SHA-256: "+v["manifest_sha256"],
        "Scope current: "+str(v["local_scope_current"]),
        "Direction: "+v["manifest"]["direction"],
        "Receipts: "+str(len(v["receipts"]))+"/2",
        "Active revision: "+str(v["active_manifest"]["revision"] if v["active_manifest"] else "-"),
        "Scan: "+v["scan_state"],
        "Publication: "+(v["publication"]["state"] if v["publication"] else "not queued"),
        "Proposal publication: "+(v["proposal_publication"]["state"] if v["proposal_publication"] else "not queued"),
        "No execution authority · "+("read-only transport enabled" if v["transport_connected"] else "transport not connected")])
