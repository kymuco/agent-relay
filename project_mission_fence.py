"""NA-09.4b: local native mission lifecycle fence, not remote cancellation.

Existing immutable grants remain the authority. Exact binding narrows them.
Persistent fences apply even after the command feature is disabled.
"""
import json
import hashlib
from project_kernel import canonical,ident,require


def exists(db,name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone())


def paused(db,owner,chat,alias,repo):
    if not exists(db,"project_mission_control"):
        return False
    return bool(db.execute("""SELECT 1 FROM project_mission_control c
        JOIN persistent_projects p ON p.id=c.project_id
        WHERE p.owner=? AND p.chat=? AND p.alias=? AND p.repository=? AND c.paused=1""",
        (owner,chat,alias,repo)).fetchone())


def fingerprint(db,oid,k):
    # Local import avoids coupling the legacy mission runtime to graph setup.
    from project_task_graph import TaskGraph,readiness,validate_graph
    _,tasks=TaskGraph._load(db,oid)
    validate_graph(tasks)
    holds=TaskGraph.steering_state(db,oid)["holds"]
    if k not in tasks or readiness(tasks[k],tasks,holds)!="ready":
        return None
    closure=set()
    def visit(name):
        if name in closure:
            return
        closure.add(name)
        for d in tasks[name]["depends_on"]:
            visit(d)
    visit(k)
    body=[dict(task=tasks[name],hold=holds.get(name)) for name in sorted(closure)]
    return hashlib.sha256(canonical(body).encode("utf-8")).hexdigest()


def reason(db,grant,now=None):
    if grant.get("agency_origin"):
        from project_agency_admission import parent_reason
        why=parent_reason(db,grant,now)
        if why:
            return why
    if paused(db,grant["owner_user_id"],grant["chat_id"],grant["project"],grant["repository"]):
        return "project_mission_paused"
    if not exists(db,"project_task_mission_bindings"):
        return None
    row=db.execute("""SELECT objective_id,task_key,fingerprint FROM project_task_mission_bindings
        WHERE mission_id=?""",(grant["mission_id"],)).fetchone()
    if row and fingerprint(db,row[0],row[1])!=row[2]:
        return "project_task_contract_changed"
    return None


def invalidate(db,now):
    # Same transaction as graph/steering or pause mutation.
    if not exists(db,"project_task_mission_bindings"):
        return
    row=db.execute("SELECT mission_id,grant_body FROM missions WHERE status='active'").fetchone()
    if row:
        why=reason(db,json.loads(row[1]),now)
        if why:
            db.execute("""UPDATE missions SET status='invalidated',ended_at=?,end_reason=?
                WHERE mission_id=? AND status='active'""",(now,why,row[0]))


class MissionFence:
    def __init__(self,graph):
        self.graph,self.kernel=graph,graph.kernel
        with self.kernel.transaction(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS project_task_mission_bindings(
                mission_id TEXT PRIMARY KEY REFERENCES missions(mission_id),
                objective_id TEXT NOT NULL,task_key TEXT NOT NULL,
                fingerprint TEXT NOT NULL,graph_revision INTEGER NOT NULL,
                FOREIGN KEY(objective_id,task_key) REFERENCES project_tasks(objective_id,task_key))""")
            db.execute("""CREATE TABLE IF NOT EXISTS project_mission_control(
                project_id TEXT PRIMARY KEY REFERENCES persistent_projects(id),
                paused INTEGER NOT NULL CHECK(paused IN (0,1)))""")

    def bind(self,oid,k,mid,revision,*,owner,policy,message_id):
        from project_task_graph import key
        oid,k,mid=ident(oid),key(k),ident(mid)
        require(type(revision) is int and 0<=revision<1<<62,"binding_revision")
        def apply(db,now):
            o=self.graph._objective(db,oid,owner,policy,writable=True)
            from project_commitment_mapping import mapped
            require(not mapped(db,oid),"mapped_commitment_task_execution_not_admitted")
            p=self.kernel.project(db,o["project_id"],owner,policy,writable=True)
            rev,tasks=self.graph._load(db,oid)
            require(rev==revision and k in tasks,"binding_stale")
            require("gateway_paths" not in tasks[k],"gateway_task_route_not_admitted")
            fp=fingerprint(db,oid,k)
            require(fp is not None,"binding_not_ready")
            row=db.execute("SELECT grant_body,status FROM missions WHERE mission_id=?",(mid,)).fetchone()
            require(row is not None and row[1]=="active","binding_mission_not_active")
            g=json.loads(row[0])
            require(g["agent_id"]==self.kernel.journal.agent_id and g["owner_user_id"]==owner
                and g["chat_id"]==policy.chat_id and g["project"]==p["alias"] and g["repository"]==p["repository"]
                and g["generation"]==policy.generation and g["expires_at"]>now
                and not g.get("shared_origin") and g["goal"]==tasks[k]["description"]
                and g["criteria"]==tasks[k]["criteria"] and not reason(db,g),"binding_scope_or_contract")
            require(not db.execute("SELECT 1 FROM mission_dispatch WHERE mission_id=?",(mid,)).fetchone(),
                "binding_already_dispatched")
            require(not db.execute("SELECT 1 FROM project_task_mission_bindings WHERE mission_id=?",(mid,)).fetchone(),
                "binding_exists")
            link=db.execute("SELECT objective_id FROM project_mission_links WHERE mission_id=?",(mid,)).fetchone()
            require(not link or link[0]==oid,"binding_objective_mismatch")
            if not link:
                db.execute("INSERT INTO project_mission_links VALUES (?,?,?)",(mid,oid,now))
            db.execute("INSERT INTO project_task_mission_bindings VALUES (?,?,?,?,?)",(mid,oid,k,fp,rev))
            return mid
        return self.kernel.change(owner,policy,message_id,"task_mission_bound",
            dict(objective_id=oid,key=k,mission_id=mid,revision=revision),apply)

    @staticmethod
    def apply_pause(db,pid,value,now):
        """Internal effect; caller must validate owner, scope and transaction."""
        require(db.in_transaction and type(value) is bool,"mission_pause")
        db.execute("""INSERT INTO project_mission_control VALUES (?,?)
            ON CONFLICT(project_id) DO UPDATE SET paused=excluded.paused""",(pid,int(value)))
        invalidate(db,now)
        if value:
            from project_agency_planning import invalidate_plans
            invalidate_plans(db,now,project_id=pid)

    def set_pause(self,pid,value,*,owner,policy,message_id):
        pid=ident(pid)
        require(type(value) is bool,"mission_pause")
        def apply(db,now):
            self.kernel.project(db,pid,owner,policy,writable=True)
            self.apply_pause(db,pid,value,now)
            return pid
        return self.kernel.change(owner,policy,message_id,"project_mission_control",
            dict(project_id=pid,paused=value),apply)

    def status(self,pid,*,owner,policy):
        self.kernel.scope(owner,policy)
        with self.kernel.transaction() as db:
            p=self.kernel.project(db,pid,owner,policy)
            rows=db.execute("""SELECT b.mission_id,b.objective_id,b.task_key,b.graph_revision,m.status,m.end_reason
                FROM project_task_mission_bindings b JOIN project_objectives o ON o.id=b.objective_id
                JOIN missions m ON m.mission_id=b.mission_id WHERE o.project_id=?
                ORDER BY m.seq DESC LIMIT 10""",(pid,)).fetchall()
            return dict(paused=paused(db,owner,policy.chat_id,p["alias"],p["repository"]),
                bindings=[dict(zip(("mission_id","objective_id","key","graph_revision","status","end_reason"),r)) for r in rows])


def command(fence,verb,arg,*,owner,policy,message_id):
    from project_task_graph import number
    args=dict(owner=owner,policy=policy)
    if verb=="mission-fence":
        v=fence.status(arg.strip(),**args)
        return "\n".join(["Native mission admission: "+("paused" if v["paused"] else "not paused"),
            "Latest task bindings (stored mission status):"]+
            [f'{x["key"]} · {x["mission_id"]} · {x["status"]} · {x["end_reason"] or "-"}' for x in v["bindings"]])
    if verb=="bind-task":
        words=arg.split()
        require(len(words)==4,"binding_syntax")
        mid=fence.bind(*words[:3],number(words[3]),message_id=message_id,**args)
        return "Task mission bound · "+mid+" · existing grant unchanged"
    require(verb in ("mission-pause","mission-resume"),"mission_pause_syntax")
    value=verb=="mission-pause"
    fence.set_pause(arg.strip(),value,message_id=message_id,**args)
    return ("Native mission admission paused; in-flight external effects may still occur." if value
        else "Native mission admission unpaused; invalidated grants are not restored.")
