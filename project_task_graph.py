"""NA-09.3a: durable objective-scoped task graph and atomic revision.

Owner edits metadata only. Acceptance is either an explicit owner statement
or an exact Host-admitted agency mission completion (not semantic certification).
"""
import json
import re

from github_work import strict_object
from project_kernel import canonical, clean, ident, require

KEY=re.compile(r"[a-z][a-z0-9_-]{0,31}")
MAX_TASKS=64
MAX_OPS=12
PAGE=10


def key(value):
    require(isinstance(value,str) and KEY.fullmatch(value),"task_key")
    return value


def fields(data):
    title=clean(data["title"],160)
    description=clean(data["description"],1200)
    criteria=data["criteria"]
    require(isinstance(criteria,list) and 1<=len(criteria)<=8,"task_criteria")
    criteria=[clean(c,400) for c in criteria]
    priority=data["priority"]
    require(type(priority) is int and 0<=priority<=100,"task_priority")
    deps=data["depends_on"]
    require(isinstance(deps,list) and len(deps)<=16,"task_dependencies")
    deps=[key(k) for k in deps]
    require(len(set(deps))==len(deps),"task_duplicate_dependency")
    result=dict(title=title,description=description,criteria=criteria,
        priority=priority,depends_on=sorted(deps))
    if "gateway_paths" in data:
        from capability_gateway import paths_valid
        paths=data["gateway_paths"]
        require(type(paths) is list and paths_valid(tuple(paths)),"task_gateway_paths")
        result["gateway_paths"]=sorted(paths)
    return result


def normalize(patch):
    require(isinstance(patch,dict) and set(patch)=={"base_revision","ops"},"task_patch")
    rev,ops=patch["base_revision"],patch["ops"]
    require(type(rev) is int and 0<=rev<(1<<62),"task_revision")
    require(isinstance(ops,list) and 1<=len(ops)<=MAX_OPS,"task_ops")
    seen=set()
    result=[]
    for op in ops:
        require(isinstance(op,dict),"task_op")
        action=op.get("op")
        k=key(op.get("key"))
        require(k not in seen,"task_duplicate_op")
        seen.add(k)
        if action in ("add","revise"):
            required={"op","key","title","description","criteria","priority","depends_on"}
            require(set(op) in (required,required|{"gateway_paths"}),"task_fields")
            result.append(dict(op=action,key=k,**fields(op)))
        elif action in ("accept","cancel"):
            require(set(op)=={"op","key","reason"},"task_fields")
            result.append(dict(op=action,key=k,reason=clean(op["reason"],600)))
        else:
            raise ValueError("task_action")
    return dict(base_revision=rev,ops=result)


def effective_acceptance(k,tasks,holds,memo):
    if k not in memo:
        t=tasks[k]
        memo[k]=(t["state"]=="accepted" and k not in holds
            and all(effective_acceptance(d,tasks,holds,memo) for d in t["depends_on"]))
    return memo[k]


def readiness(task,tasks,holds=(),memo=None):
    if task["state"]=="cancelled":
        return "cancelled"
    memo={} if memo is None else memo
    if task["key"] in holds:
        return "review_required"
    ready=all(effective_acceptance(d,tasks,holds,memo) for d in task["depends_on"])
    if task["state"]=="accepted":
        return "accepted" if ready else "review_required"
    return "ready" if ready else "blocked"


def validate_graph(tasks):
    require(len(tasks)<=MAX_TASKS,"task_capacity")
    for k,t in tasks.items():
        require(k not in t["depends_on"] and all(d in tasks for d in t["depends_on"]),
                "task_missing_or_self_dependency")
    visiting=set()
    visited=set()
    def visit(k):
        require(k not in visiting,"task_cycle")
        if k in visited:
            return
        visiting.add(k)
        for d in tasks[k]["depends_on"]:
            visit(d)
        visiting.remove(k)
        visited.add(k)
    for k in tasks:
        visit(k)


class TaskGraph:
    def __init__(self,kernel):
        self.kernel=kernel
        with kernel.transaction(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS project_task_heads(
                objective_id TEXT PRIMARY KEY REFERENCES project_objectives(id),
                revision INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS project_tasks(
                objective_id TEXT NOT NULL REFERENCES project_objectives(id),
                task_key TEXT NOT NULL,body TEXT NOT NULL,
                PRIMARY KEY(objective_id,task_key))""")
            db.execute("""CREATE TABLE IF NOT EXISTS project_task_revisions(
                objective_id TEXT NOT NULL REFERENCES project_objectives(id),
                revision INTEGER NOT NULL,patch TEXT NOT NULL,
                owner INTEGER NOT NULL,chat INTEGER NOT NULL,message_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                PRIMARY KEY(objective_id,revision))""")
            # Holds are enforced even when the steering command feature is off.
            db.execute("""CREATE TABLE IF NOT EXISTS project_steering_events(
                objective_id TEXT NOT NULL REFERENCES project_objectives(id),
                revision INTEGER NOT NULL,intent_id TEXT,
                kind TEXT NOT NULL,body TEXT NOT NULL,
                PRIMARY KEY(objective_id,revision),UNIQUE(objective_id,intent_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS project_steering_holds(
                objective_id TEXT NOT NULL,task_key TEXT NOT NULL,revision INTEGER NOT NULL,
                PRIMARY KEY(objective_id,task_key),
                FOREIGN KEY(objective_id,task_key) REFERENCES project_tasks(objective_id,task_key))""")

    @staticmethod
    def steering_state(db,oid):
        revision=db.execute("SELECT coalesce(max(revision),0) FROM project_steering_events WHERE objective_id=?",
            (oid,)).fetchone()[0]
        holds=dict(db.execute("SELECT task_key,revision FROM project_steering_holds WHERE objective_id=?",(oid,)))
        requirements=[json.loads(body) for body, in db.execute("""SELECT body FROM project_steering_events
            WHERE objective_id=? AND kind='apply' ORDER BY revision""",(oid,))]
        return dict(revision=revision,holds=holds,requirements=requirements)

    def _objective(self,db,oid,owner,policy,*,writable=False):
        row=db.execute("SELECT project_id,goal FROM project_objectives WHERE id=?",(ident(oid),)).fetchone()
        require(row is not None,"objective_not_found")
        p=self.kernel.project(db,row[0],owner,policy,writable=writable)
        return dict(id=oid,project_id=p["id"],alias=p["alias"],goal=row[1],scope_current=p["scope_current"])

    @staticmethod
    def _load(db,oid):
        row=db.execute("SELECT revision FROM project_task_heads WHERE objective_id=?",(oid,)).fetchone()
        rev=row[0] if row else 0
        tasks={k:json.loads(body) for k,body in db.execute(
            "SELECT task_key,body FROM project_tasks WHERE objective_id=?",(oid,))}
        return rev,tasks

    def revise(self,oid,patch,*,owner,policy,message_id):
        oid=ident(oid)
        patch=normalize(patch)
        request=dict(objective_id=oid,patch=patch)
        def apply(db,now):
            self._objective(db,oid,owner,policy,writable=True)
            return str(self.apply_patch(db,oid,patch,owner,policy.chat_id,message_id,now))
        return int(self.kernel.change(owner,policy,message_id,"task_graph_revised",request,apply))

    @classmethod
    def apply_patch(cls,db,oid,patch,owner,chat,message_id,now):
        """Internal mutation; caller must check authority in same transaction."""
        rev,tasks=cls._load(db,oid)
        require(rev==patch["base_revision"],"task_stale_revision")
        newrev=rev+1
        # Acceptance must refer to a previously existing ready task,
        # never a newly created or newly unblocked item in this patch.
        validate_graph(tasks)
        holds=cls.steering_state(db,oid)["holds"]
        memo={}
        before={k:readiness(t,tasks,holds,memo) for k,t in tasks.items()}
        for op in patch["ops"]:
            k,action=op["key"],op["op"]
            if action=="add":
                require(k not in tasks,"task_key_used")
                tasks[k]=dict(key=k,state="open",created_revision=newrev,revision=newrev,
                    reason="",**{f:op[f] for f in ("title","description","criteria","priority","depends_on")})
                if "gateway_paths" in op:
                    tasks[k]["gateway_paths"]=op["gateway_paths"]
                continue
            require(k in tasks and tasks[k]["state"]=="open","task_not_open")
            old=tasks[k]
            if action=="revise":
                tasks[k]={**old,**{f:op[f] for f in ("title","description","criteria","priority","depends_on")},
                    "revision":newrev}
                # An omitted scope must not silently route a scoped task
                # through a legacy worker after an ordinary plan revision.
                if "gateway_paths" in op:
                    tasks[k]["gateway_paths"]=op["gateway_paths"]
            else:
                require(action!="accept" or before[k]=="ready","task_not_ready")
                tasks[k]={**old,"revision":newrev,"state":"accepted" if action=="accept" else "cancelled",
                    "reason":op["reason"]}
                if action=="accept" and "result_admission" in patch:
                    tasks[k]["acceptance"]=patch["result_admission"]
        validate_graph(tasks)
        for op in patch["ops"]:
            k=op["key"]
            db.execute("""INSERT INTO project_tasks VALUES (?,?,?)
                ON CONFLICT(objective_id,task_key) DO UPDATE SET body=excluded.body""",
                (oid,k,canonical(tasks[k])))
        db.execute("""INSERT INTO project_task_heads VALUES (?,?)
            ON CONFLICT(objective_id) DO UPDATE SET revision=excluded.revision""",(oid,newrev))
        db.execute("INSERT INTO project_task_revisions VALUES (?,?,?,?,?,?,?)",
            (oid,newrev,canonical(patch),owner,chat,message_id,now))
        from project_mission_fence import invalidate
        invalidate(db,now)
        return newrev

    def snapshot(self,oid,*,owner,policy):
        self.kernel.scope(owner,policy)
        with self.kernel.transaction() as db:
            o=self._objective(db,oid,owner,policy)
            rev,tasks=self._load(db,oid)
            validate_graph(tasks)
            steering=self.steering_state(db,oid)
            holds=steering["holds"]
            memo={}
            rows=[{**t,"readiness":readiness(t,tasks,holds,memo),
                "review_revision":holds.get(t["key"]),
                "blocked_by":[d for d in t["depends_on"] if not effective_acceptance(d,tasks,holds,memo)]}
                for t in tasks.values()]
            rows.sort(key=lambda t:(-t["priority"],t["created_revision"],t["key"]))
            ready=[t["key"] for t in rows if t["readiness"]=="ready"]
            return dict(objective=o,revision=rev,tasks=rows,steering=steering,
                next_candidate=ready[0] if ready and o["scope_current"] else None,
                execution_authorized=False)

    def history(self,oid,*,owner,policy,before=None):
        self.kernel.scope(owner,policy)
        require(before is None or type(before) is int and 0<before<(1<<62),"task_history_cursor")
        with self.kernel.transaction() as db:
            self._objective(db,oid,owner,policy)
            rows=db.execute("""SELECT revision,patch,message_id,created_at FROM project_task_revisions
                WHERE objective_id=? AND (? IS NULL OR revision<?) ORDER BY revision DESC LIMIT ?""",
                (oid,before,before,PAGE+1)).fetchall()
            return dict(items=[dict(revision=r,patch=json.loads(p),message_id=m,created_at=t)
                for r,p,m,t in rows[:PAGE]],next_before=rows[PAGE-1][0] if len(rows)>PAGE else None)


def number(text):
    require(text.isascii() and text.isdigit() and len(text)<=18,"task_cursor")
    return int(text)


def command(graph,verb,arg,*,owner,policy,message_id):
    args=dict(owner=owner,policy=policy)
    if verb=="plan":
        head,sep,body=arg.partition("|")
        require(sep and len(body)<=16000,"task_syntax")
        rev=graph.revise(head.strip(),strict_object(body.strip()),message_id=message_id,**args)
        return f"Plan revision {rev} recorded · metadata only; no execution"
    words=arg.split()
    require(len(words) in (1,2),"task_syntax")
    oid=words[0]
    if verb=="plan-history":
        v=graph.history(oid,before=number(words[1]) if len(words)==2 else None,**args)
        lines=["Plan history (owner / model / Host metadata)"]
        for item in v["items"]:
            p=item["patch"]
            lines.append(f'Revision {item["revision"]} · '+(
                "steering:"+p["steering_event"] if "steering_event" in p else
                ("Host completion · " if "result_admission" in p else "")+", ".join(
                o["op"]+":"+o["key"] for o in p["ops"])))
        if v["next_before"] is not None:
            lines.append("Next before: "+str(v["next_before"]))
        return "\n".join(lines)
    v=graph.snapshot(oid,**args)
    if verb=="task":
        require(len(words)==2,"task_syntax")
        k=key(words[1])
        t=next((t for t in v["tasks"] if t["key"]==k),None)
        require(t is not None,"task_not_found")
        return (f'{k} · {t["readiness"]} · priority {t["priority"]} · rev {t["revision"]}\n'
            +t["title"]+"\n"+t["description"]+"\nCriteria: "+"; ".join(t["criteria"])
            +"\nDependencies: "+(", ".join(t["depends_on"]) or "-")
            +"\nReason: "+(t["reason"] or "-")
            +("\nHost-admitted mission: "+t["acceptance"]["mission_id"]
              +"\nCompletion digest: "+t["acceptance"]["completion_sha256"]
              +"\nNot independent semantic certification." if "acceptance" in t
              else "\nOwner acceptance is not verified execution."))
    require(verb=="tasks","task_syntax")
    offset=number(words[1]) if len(words)==2 else 0
    rows=v["tasks"]
    lines=[f'Plan revision {v["revision"]} · tasks {len(rows)}',
        "Scope: "+("configured" if v["objective"]["scope_current"] else "changed"),
        "Steering revision: "+str(v["steering"]["revision"]),
        "Next candidate (not dispatched): "+(v["next_candidate"] or "-")]
    lines.extend(f'{t["key"]} · {t["readiness"]} · {t["priority"]} · {t["title"]}'
        for t in rows[offset:offset+PAGE])
    if offset+PAGE<len(rows):
        lines.append("Next offset: "+str(offset+PAGE))
    return "\n".join(lines)
