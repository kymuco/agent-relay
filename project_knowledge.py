"""NA-09.5a: append-only project knowledge and historical evidence references.

A note is an owner statement, not a verified finding, grant or steering
command. Recorded result references retain exact historical provenance.
"""
import hashlib
import json
import uuid

from github_work import strict_object
from project_kernel import canonical,clean,ident,require

KINDS=frozenset(("decision","finding","hypothesis","open_question","rejected_approach"))
MAX_ACTIVE=24
MAX_REFS=4
PAGE=10
CONTEXT_RESULTS=6


def version(value):
    require(type(value) is int and 0<=value<1<<62,"knowledge_revision")
    return value


def number(text):
    require(text.isascii() and text.isdigit() and len(text)<=18,"knowledge_cursor")
    return int(text)


def revision(db,pid):
    return db.execute("SELECT coalesce(max(revision),0) FROM project_knowledge_events WHERE project_id=?",
        (pid,)).fetchone()[0]


def active(db,pid):
    return db.execute("""SELECT e.id,e.revision,e.body FROM project_knowledge_events e
        WHERE e.project_id=? AND e.kind='record' AND NOT EXISTS(
            SELECT 1 FROM project_knowledge_events n WHERE n.project_id=e.project_id AND n.replaces=e.id)
        ORDER BY e.revision""",(pid,)).fetchall()


def note(row):
    nid,rev,body=row
    return dict(id=nid,revision=rev,**json.loads(body))


RESULT_QUERY="""FROM project_mission_links l
    JOIN project_objectives o ON o.id=l.objective_id
    JOIN missions m ON m.mission_id=l.mission_id
    JOIN mission_task_ledger t ON t.mission_id=m.mission_id
    WHERE o.project_id=? AND t.event_id IS NOT NULL AND t.result_body IS NOT NULL"""


def evidence_row(row,p,owner,chat,agent_id):
    mid,task_no,event_id,body,grant,oid=row
    g=json.loads(grant)
    result=json.loads(body)
    require(g.get("mission_id")==mid and g.get("owner_user_id")==owner and g.get("chat_id")==chat
        and g.get("agent_id")==agent_id and g.get("project")==p["alias"] and g.get("repository")==p["repository"]
        and result.get("mission_id")==mid and result.get("event_id")==event_id
        and result.get("repository")==p["repository"] and result.get("project")==p["alias"],
        "knowledge_evidence_identity")
    # Deliberately do not pass worker report prose, arbitrary result fields
    # or current-remote assertions through this read model.
    return dict(mission_id=mid,objective_id=oid,task_no=task_no,event_id=event_id,
        body_sha256=hashlib.sha256(body.encode("utf-8")).hexdigest(),
        source="host_recorded_historical_result",
        work_status=result.get("work_status"),remote_verified=result.get("remote_verified") is True,
        commit_sha=result.get("commit_sha") if result.get("remote_verified") is True else None,
        observed_at=result.get("observed_at"),evidence_level=result.get("evidence_level"),
        lineage_status=result.get("lineage_status"))


def evidence(db,p,owner,chat,agent_id,*,limit=PAGE,offset=0):
    count=db.execute("SELECT count(*) "+RESULT_QUERY,(p["id"],)).fetchone()[0]
    rows=db.execute("SELECT m.mission_id,t.task_no,t.event_id,t.result_body,m.grant_body,o.id "
        +RESULT_QUERY+" ORDER BY m.seq DESC,t.task_no DESC LIMIT ? OFFSET ?",(p["id"],limit,offset)).fetchall()
    return dict(total=count,items=[evidence_row(r,p,owner,chat,agent_id) for r in rows])


def planning_context(db,p,owner,chat,agent_id):
    # Existing knowledge remains part of the planning contract if its UI
    # is switched off. No new tables or writes during a context read.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_knowledge_events'").fetchone():
        return None
    out=dict(revision=revision(db,p["id"]),active_notes=[note(r) for r in active(db,p["id"])],
        recent_results=evidence(db,p,owner,chat,agent_id,limit=CONTEXT_RESULTS),
        results_order="mission_creation_desc_task_no_desc",authority="none")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_consolidation_attempts'").fetchone():
        rows=db.execute("""SELECT id,decision,claim_body FROM project_consolidation_attempts
            WHERE project_id=? AND state='observed' ORDER BY seq DESC LIMIT 6""",(p["id"],)).fetchall()
        out["advisory_results"]=[dict(attempt_id=i,source="model_proposal",authority="none",
            evidence=json.loads(c)["context"]["evidence"],notes=json.loads(d)["notes"]) for i,d,c in rows]
        out["advisory_count"]=db.execute("""SELECT count(*) FROM project_consolidation_attempts
            WHERE project_id=? AND state='observed'""",(p["id"],)).fetchone()[0]
    return out


class ProjectKnowledge:
    def __init__(self,kernel):
        self.kernel=kernel
        with kernel.transaction(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS project_knowledge_events(
                id TEXT PRIMARY KEY,project_id TEXT NOT NULL REFERENCES persistent_projects(id),
                revision INTEGER NOT NULL,kind TEXT NOT NULL CHECK(kind IN ('record','retire')),
                body TEXT NOT NULL,replaces TEXT UNIQUE REFERENCES project_knowledge_events(id),
                created_at INTEGER NOT NULL,UNIQUE(project_id,revision))""")

    def _current(self,db,pid,owner,policy,base):
        p=self.kernel.project(db,pid,owner,policy,writable=True)
        require(revision(db,pid)==base,"knowledge_stale")
        return p

    @staticmethod
    def _target(db,pid,nid):
        require(any(row[0]==nid for row in active(db,pid)),"knowledge_not_active")

    def remember(self,pid,patch,*,owner,policy,message_id):
        pid=ident(pid)
        require(isinstance(patch,dict) and {"base_revision","kind","title","body"}<=set(patch)
            and not set(patch)-{"base_revision","kind","title","body","supersedes","evidence"},"knowledge_fields")
        base=version(patch["base_revision"])
        kind=patch["kind"]
        require(isinstance(kind,str) and kind in KINDS,"knowledge_kind")
        title,body=clean(patch["title"],160),clean(patch["body"],1200)
        replaces=patch.get("supersedes")
        if replaces is not None:
            replaces=ident(replaces)
        refs=patch.get("evidence",[])
        require(isinstance(refs,list) and len(refs)<=MAX_REFS,"knowledge_refs")
        checked=[]
        for ref in refs:
            require(isinstance(ref,dict) and set(ref)=={"mission_id","event_id"},"knowledge_ref")
            mid=ident(ref["mission_id"])
            event=clean(ref["event_id"],128)
            checked.append(dict(mission_id=mid,event_id=event))
        require(len({(r["mission_id"],r["event_id"]) for r in checked})==len(checked),"knowledge_duplicate_ref")
        request=dict(project_id=pid,base_revision=base,kind=kind,title=title,body=body,
            supersedes=replaces,evidence=checked)
        def apply(db,now):
            p=self._current(db,pid,owner,policy,base)
            if replaces:
                self._target(db,pid,replaces)
            else:
                require(len(active(db,pid))<MAX_ACTIVE,"knowledge_capacity")
            proofs=[]
            for ref in checked:
                rows=db.execute("SELECT m.mission_id,t.task_no,t.event_id,t.result_body,m.grant_body,o.id "
                    +RESULT_QUERY+" AND m.mission_id=? AND t.event_id=?",
                    (pid,ref["mission_id"],ref["event_id"])).fetchall()
                require(len(rows)==1,"knowledge_evidence_not_found")
                proofs.append(evidence_row(rows[0],p,owner,policy.chat_id,self.kernel.journal.agent_id))
            nid=uuid.uuid4().hex
            record=dict(kind=kind,title=title,body=body,source="owner_statement",
                owner_message_id=message_id,evidence=proofs,supersedes=replaces)
            db.execute("INSERT INTO project_knowledge_events VALUES (?,?,?,?,?,?,?)",
                (nid,pid,base+1,"record",canonical(record),replaces,now))
            return nid
        return self.kernel.change(owner,policy,message_id,"project_knowledge_recorded",request,apply)

    def retire(self,pid,nid,base,reason,*,owner,policy,message_id):
        pid,nid,base=ident(pid),ident(nid),version(base)
        reason=clean(reason,600)
        request=dict(project_id=pid,note_id=nid,base_revision=base,reason=reason)
        def apply(db,now):
            self._current(db,pid,owner,policy,base)
            self._target(db,pid,nid)
            rid=uuid.uuid4().hex
            db.execute("INSERT INTO project_knowledge_events VALUES (?,?,?,?,?,?,?)",
                (rid,pid,base+1,"retire",canonical(dict(reason=reason,owner_message_id=message_id)),nid,now))
            return rid
        return self.kernel.change(owner,policy,message_id,"project_knowledge_retired",request,apply)

    def history(self,pid,*,owner,policy,before=None):
        self.kernel.scope(owner,policy)
        require(before is None or type(before) is int and 0<before<1<<62,"knowledge_cursor")
        with self.kernel.transaction() as db:
            self.kernel.project(db,pid,owner,policy)
            rows=db.execute("""SELECT id,revision,kind,body,replaces FROM project_knowledge_events
                WHERE project_id=? AND (? IS NULL OR revision<?) ORDER BY revision DESC LIMIT ?""",
                (pid,before,before,PAGE+1)).fetchall()
            live={r[0] for r in active(db,pid)}
            return dict(revision=revision(db,pid),active_count=len(live),
                items=[dict(id=n,revision=r,event_kind=k,record=json.loads(b),replaces=x,active=n in live)
                    for n,r,k,b,x in rows[:PAGE]],
                next_before=rows[PAGE-1][1] if len(rows)>PAGE else None)

    def show(self,pid,nid,*,owner,policy):
        self.kernel.scope(owner,policy)
        with self.kernel.transaction() as db:
            self.kernel.project(db,pid,owner,policy)
            row=db.execute("""SELECT revision,kind,body,replaces FROM project_knowledge_events
                WHERE project_id=? AND id=?""",(pid,ident(nid))).fetchone()
            require(row is not None,"knowledge_not_found")
            successor=db.execute("SELECT id,kind,revision FROM project_knowledge_events WHERE project_id=? AND replaces=?",
                (pid,nid)).fetchone()
            return dict(id=nid,revision=row[0],event_kind=row[1],record=json.loads(row[2]),replaces=row[3],
                successor=dict(id=successor[0],kind=successor[1],revision=successor[2]) if successor else None,
                active=row[1]=="record" and not successor)

    def evidence(self,pid,*,owner,policy,offset=0):
        self.kernel.scope(owner,policy)
        require(type(offset) is int and 0<=offset<1<<62,"knowledge_cursor")
        with self.kernel.transaction() as db:
            p=self.kernel.project(db,pid,owner,policy)
            return evidence(db,p,owner,policy.chat_id,self.kernel.journal.agent_id,offset=offset)


def command(memory,verb,arg,*,owner,policy,message_id):
    args=dict(owner=owner,policy=policy)
    if verb=="remember":
        head,sep,body=arg.partition("|")
        require(sep and len(body)<=8000,"knowledge_syntax")
        nid=memory.remember(head.strip(),strict_object(body.strip()),message_id=message_id,**args)
        return "Knowledge recorded · "+nid+" · owner statement; no execution"
    if verb=="forget-note":
        head,sep,reason=arg.partition("|")
        words=head.split()
        require(sep and len(words)==3,"knowledge_syntax")
        pid,rev,nid=words
        rid=memory.retire(pid,nid,number(rev),reason,message_id=message_id,**args)
        return "Note retired from active context · "+rid+" · history retained"
    words=arg.split()
    require(len(words) in (1,2),"knowledge_syntax")
    pid=words[0]
    if verb=="knowledge-show":
        require(len(words)==2,"knowledge_syntax")
        v=memory.show(pid,words[1],**args)
        return canonical(v)
    if verb=="knowledge-evidence":
        offset=number(words[1]) if len(words)==2 else 0
        v=memory.evidence(pid,offset=offset,**args)
        lines=[f'Historical Host results · {v["total"]}']
        lines.extend(f'{r["mission_id"]} · task {r["task_no"]} · {r["event_id"]} · {r["work_status"]}'
            for r in v["items"])
        if offset+PAGE<v["total"]:
            lines.append("Next offset: "+str(offset+PAGE))
        return "\n".join(lines)
    require(verb=="knowledge","knowledge_syntax")
    v=memory.history(pid,before=number(words[1]) if len(words)==2 else None,**args)
    lines=[f'Knowledge revision {v["revision"]} · active {v["active_count"]}']
    lines.extend(f'{r["id"]} · rev {r["revision"]} · '+("active" if r["active"] else "history")
        +" · "+r["record"].get("kind",r["event_kind"])+" · "+r["record"].get("title",r["record"].get("reason",""))[:120]
        for r in v["items"])
    if v["next_before"] is not None:
        lines.append("Next before: "+str(v["next_before"]))
    return "\n".join(lines)
