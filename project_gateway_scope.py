"""PA-01a: owner-recorded remote project scope and read-only task binding.

A scope is metadata for future admission, NOT an execution grant. No model,
network, mission creation, debit, or mutation of existing authority here.
"""
import json
import hashlib

from capability_gateway import paths_valid, REPOSITORY, integer
from collaboration_protocol import valid_base, matches, SHA_RE
from project_kernel import canonical, ident, require
from project_task_graph import TaskGraph, key
from project_mission_fence import fingerprint, paused


SCHEMA = "project.gateway-scope.v1"
OBJECTIVE_SCHEMA = "project.gateway-objective-scope.v1"


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def normalize(value):
    require(type(value) is dict and set(value)=={"repository_id","base","base_tree","paths"},
            "gateway_project_scope_fields")
    require(integer(value["repository_id"],1,2**63-1)
            and valid_base(value["base"]) and matches(value["base_tree"],SHA_RE),
            "gateway_project_scope_identity")
    ref=value["base"]["ref"]
    parts=ref.split("/")
    require(not ref.casefold().startswith("refs/heads/agentrelay/")
            and all(p and not p.startswith(".") and not p.endswith((".lock",".")) for p in parts),
            "gateway_project_scope_ref")
    paths=value["paths"]
    require(type(paths) is list and paths_valid(tuple(paths)),"gateway_project_scope_paths")
    return dict(repository_id=value["repository_id"],base=dict(value["base"]),
                base_tree=value["base_tree"],paths=sorted(paths))


REMOTE_SETTLEMENT_POLICY=dict(schema_version=1,mode="bounded_gateway_evidence_and_settlement",
    source_reads=1,completion_attempts=1,replay_interrupted=False,semantic_repair=False)


def registered_scope(db,pid,owner,chat,agent_id):
    """Revalidate the exact persisted owner receipt, without network I/O."""
    from project_mission_fence import exists
    require(exists(db,"project_gateway_scopes"),"gateway_project_scope_missing")
    p=db.execute("SELECT alias,repository FROM persistent_projects WHERE id=? AND owner=? AND chat=?",
                 (pid,owner,chat)).fetchone()
    require(p is not None,"project_not_found")
    row=db.execute("SELECT body,sha256 FROM project_gateway_scopes WHERE project_id=?",(pid,)).fetchone()
    require(row is not None,"gateway_project_scope_missing")
    body=json.loads(row[0])
    require(type(body) is dict and set(body)=={"schema","project_id","alias","repository","agent_id",
            "owner","chat","source_message_id","created_at","scope"}
            and canonical(body)==row[0] and digest(body)==row[1]
            and body["schema"]==SCHEMA and body["project_id"]==pid
            and (body["alias"],body["repository"])==p
            and body["agent_id"]==agent_id and body["owner"]==owner and body["chat"]==chat
            and normalize(body["scope"])==body["scope"],"gateway_project_scope_corrupt")
    receipt=db.execute("""SELECT owner,kind,request,result_id,created_at FROM project_changes
        WHERE chat=? AND message_id=?""",(chat,body["source_message_id"])).fetchone()
    require(receipt==(owner,"gateway_project_scope_registered",
        canonical(dict(project_id=pid,scope=body["scope"])),row[1],body["created_at"]),
        "gateway_project_scope_receipt")
    return body,row[1]


def objective_project(db,oid):
    row=db.execute("SELECT project_id FROM project_objectives WHERE id=?",(ident(oid),)).fetchone()
    require(row is not None,"objective_not_found")
    return row[0]


def registered_for_objective(db,pid,oid,owner,chat,agent_id):
    """An objective pin is immutable and does not rewrite the project default.

    Always verify the project default receipt and exact route identity.
    A present but invalid override must never fall back to the old root.
    """
    from project_mission_fence import exists
    require(objective_project(db,oid)==pid,"gateway_objective_project")
    parent,parent_sha=registered_scope(db,pid,owner,chat,agent_id)
    row=(db.execute("SELECT body,sha256 FROM project_gateway_objective_scopes WHERE objective_id=?",
                    (oid,)).fetchone() if exists(db,"project_gateway_objective_scopes") else None)
    if row is None:
        return parent,parent_sha
    body=json.loads(row[0])
    require(type(body) is dict and set(body)==set(parent)|{"objective_id","project_scope_sha256"}
            and canonical(body)==row[0] and digest(body)==row[1]
            and body["schema"]==OBJECTIVE_SCHEMA and body["objective_id"]==oid
            and body["project_scope_sha256"]==parent_sha
            and all(body[k]==parent[k] for k in ("project_id","alias","repository","agent_id","owner","chat"))
            and normalize(body["scope"])==body["scope"]
            and body["scope"]["repository_id"]==parent["scope"]["repository_id"],
            "gateway_objective_scope_corrupt")
    receipt=db.execute("""SELECT owner,kind,request,result_id,created_at FROM project_changes
        WHERE chat=? AND message_id=?""",(chat,body["source_message_id"])).fetchone()
    require(receipt==(owner,"gateway_objective_scope_registered",
        canonical(dict(objective_id=oid,project_id=pid,project_scope_sha256=parent_sha,
                       scope=body["scope"])),row[1],body["created_at"]),
        "gateway_objective_scope_receipt")
    return body,row[1]


def parent_scope(db,g):
    p=g["project"]
    body,sha=registered_for_objective(db,p["id"],g["objective"]["id"],
                                      g["owner"],g["chat"],g["agent_id"])
    require(sha==g["gateway_scope_sha256"] and body["alias"]==p["alias"]
            and body["repository"]==p["repository"],"agency_gateway_scope_changed")
    return body["scope"]


def route_live(db,g,policy):
    try:
        scope=parent_scope(db,g)
        p=g["project"]
        return (policy.project_agency_enabled and policy.agency_runtime_enabled
                and policy.execution_enabled and g["owner"] in policy.owners
                and g["chat"]==policy.chat_id and g["generation"]==policy.generation
                and policy.projects.get(p["alias"])==p["repository"]
                and (p["alias"],p["repository"],scope["repository_id"]) in policy.agency_gateway_projects)
    except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
        return False


def task_contract(db,g,task_key):
    scope=parent_scope(db,g)
    oid=g["objective"]["id"]
    require(db.execute("SELECT project_id FROM project_objectives WHERE id=?",(oid,)).fetchone()
            ==(g["project"]["id"],),"agency_gateway_objective")
    from project_commitment_mapping import mapped
    require(not mapped(db,oid),"gateway_project_shared_origin")
    _,tasks=TaskGraph._load(db,oid)
    task=tasks.get(task_key)
    require(task is not None and fingerprint(db,oid,task_key) is not None,
            "gateway_project_task_not_ready")
    require(not task["depends_on"],"gateway_project_dependency_uncomposed")
    paths=task.get("gateway_paths")
    require(type(paths) is list and paths_valid(tuple(paths))
            and paths==sorted(paths) and set(paths)<=set(scope["paths"]),"gateway_project_task_scope")
    return dict(schema="project.gateway-child.v1",scope_sha256=g["gateway_scope_sha256"],
        repository_id=scope["repository_id"],base=scope["base"],base_tree=scope["base_tree"],paths=paths)


def child_contract(m):
    """Historical shape only; never a substitute for the live parent gate."""
    try:
        origin=m.get("agency_origin")
        if not isinstance(origin,dict) or m.get("shared_origin") is not None:
            return None
        c=origin.get("gateway_contract")
        if (not isinstance(c,dict) or set(c)!={"schema","scope_sha256","repository_id","base","base_tree","paths"}
                or c["schema"]!="project.gateway-child.v1"
                or origin.get("settlement_policy")!=REMOTE_SETTLEMENT_POLICY
                or origin.get("runtime_policy")!="continuous_activity_v1"
                or not isinstance(c["scope_sha256"],str)
                or len(c["scope_sha256"])!=64
                or any(x not in "0123456789abcdef" for x in c["scope_sha256"])):
            return None
        data={k:c[k] for k in ("repository_id","base","base_tree","paths")}
        if normalize(data)!=data:
            return None
        return c
    except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
        return None


def live_child(db,m,policy,now):
    """Revalidate local authority in the caller's journal snapshot."""
    try:
        c=child_contract(m)
        if c is None or not m["created_at"]<=now<m["expires_at"]:
            return None
        from project_agency_admission import _parent
        from project_mission_fence import reason
        parent=_parent(db,m["agency_origin"])
        if (parent is None or not route_live(db,parent[0],policy)
                or reason(db,m,now) is not None):
            return None
        return c
    except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
        return None


def remote_origin_live(db,m,policy,now):
    """Preserve the existing shared lane and separately admit agency children."""
    from collaboration_protocol import encode
    if m.get("agency_origin") is not None:
        return live_child(db,m,policy,now) is not None
    origin=m.get("shared_origin")
    return bool(isinstance(origin,dict) and origin.get("dynamic")
                and encode(origin).decode("utf-8") in policy.dynamic_origins)


class ProjectGatewayScope:
    def __init__(self,kernel):
        self.kernel=kernel
        with kernel.transaction(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS project_gateway_scopes(
                project_id TEXT PRIMARY KEY REFERENCES persistent_projects(id),
                body TEXT NOT NULL,sha256 TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS project_gateway_objective_scopes(
                objective_id TEXT PRIMARY KEY REFERENCES project_objectives(id),
                body TEXT NOT NULL,sha256 TEXT NOT NULL)""")

    def register(self,pid,value,*,owner,policy,message_id,selected):
        """Immutable initial scope. selected is the trusted runtime route map.

        A supplied root is a pin, not a remote observation. Future admission
        must read Git objects and check this root and the parent grant afresh.
        """
        pid=ident(pid)
        data=normalize(value)
        def apply(db,now):
            p=self.kernel.project(db,pid,owner,policy,writable=True)
            require(matches(p["repository"],REPOSITORY)
                    and selected.get(p["alias"])==(p["repository"],data["repository_id"]),
                    "gateway_project_route_mismatch")
            require(not db.execute("SELECT 1 FROM project_gateway_scopes WHERE project_id=?",(pid,)).fetchone(),
                    "gateway_project_scope_exists")
            body=dict(schema=SCHEMA,project_id=pid,alias=p["alias"],repository=p["repository"],
                      agent_id=self.kernel.journal.agent_id,owner=owner,chat=policy.chat_id,
                      source_message_id=message_id,created_at=now,scope=data)
            sha=digest(body)
            db.execute("INSERT INTO project_gateway_scopes VALUES (?,?,?)",(pid,canonical(body),sha))
            return sha
        return self.kernel.change(owner,policy,message_id,"gateway_project_scope_registered",
            dict(project_id=pid,scope=data),apply)

    def register_objective(self,oid,value,*,owner,policy,message_id,selected):
        """Explicit owner-only pin for a fresh objective on the existing route."""
        from project_mission_fence import exists
        from project_commitment_mapping import mapped
        oid=ident(oid)
        data=normalize(value)
        # Build request identity from the existing immutable project receipt.
        self.kernel.scope(owner,policy)
        with self.kernel.transaction() as db:
            pid=objective_project(db,oid)
            self.kernel.project(db,pid,owner,policy,writable=True)
            _,parent_sha=registered_scope(db,pid,owner,policy.chat_id,self.kernel.journal.agent_id)
        request=dict(objective_id=oid,project_id=pid,project_scope_sha256=parent_sha,scope=data)

        def apply(db,now):
            p=self.kernel.project(db,pid,owner,policy,writable=True)
            require(objective_project(db,oid)==pid,"gateway_objective_project")
            parent,sha=registered_scope(db,pid,owner,policy.chat_id,self.kernel.journal.agent_id)
            require(sha==parent_sha and data["repository_id"]==parent["scope"]["repository_id"]
                    and selected.get(p["alias"])==(p["repository"],data["repository_id"])
                    and (p["alias"],p["repository"],data["repository_id"]) in policy.agency_gateway_projects,
                    "gateway_objective_route_mismatch")
            require(not db.execute("SELECT 1 FROM project_gateway_objective_scopes WHERE objective_id=?",
                                   (oid,)).fetchone(),"gateway_objective_scope_exists")
            require(not mapped(db,oid),"gateway_objective_shared_origin")
            # No retroactive pin changes, even if prior authority was revoked,
            # a planning request failed, or all existing tasks were cancelled.
            for table in ("project_task_heads","project_tasks","project_task_revisions",
                          "project_steering_events","project_planning_requests",
                          "project_mission_links","project_agency_grants"):
                require(not exists(db,table) or not db.execute(
                    "SELECT 1 FROM "+table+" WHERE objective_id=? LIMIT 1",(oid,)).fetchone(),
                    "gateway_objective_not_fresh")
            body=dict(schema=OBJECTIVE_SCHEMA,objective_id=oid,project_id=pid,
                      project_scope_sha256=sha,alias=p["alias"],repository=p["repository"],
                      agent_id=self.kernel.journal.agent_id,owner=owner,chat=policy.chat_id,
                      source_message_id=message_id,created_at=now,scope=data)
            checksum=digest(body)
            db.execute("INSERT INTO project_gateway_objective_scopes VALUES (?,?,?)",
                       (oid,canonical(body),checksum))
            return checksum
        return self.kernel.change(owner,policy,message_id,"gateway_objective_scope_registered",request,apply)

    def show_objective(self,oid,*,owner,policy,selected):
        self.kernel.scope(owner,policy)
        with self.kernel.transaction() as db:
            pid=objective_project(db,oid)
            p=self.kernel.project(db,pid,owner,policy)
            body,sha=registered_for_objective(db,pid,oid,owner,policy.chat_id,self.kernel.journal.agent_id)
            return dict(contract=body,scope_sha256=sha,
                        route_current=p["scope_current"] and selected.get(p["alias"])==(
                            p["repository"],body["scope"]["repository_id"]),
                        root_observed=False,execution_authorized=False)

    def _read(self,db,pid,owner,policy,selected):
        p=self.kernel.project(db,pid,owner,policy)
        body,sha=registered_scope(db,pid,owner,policy.chat_id,self.kernel.journal.agent_id)
        current=p["scope_current"] and selected.get(p["alias"])==(
            p["repository"],body["scope"]["repository_id"])
        return dict(contract=body,scope_sha256=sha,route_current=current,
                    root_observed=False,execution_authorized=False)

    def show(self,pid,*,owner,policy,selected):
        self.kernel.scope(owner,policy)
        with self.kernel.transaction() as db:
            return self._read(db,ident(pid),owner,policy,selected)

    def preview_task(self,oid,task_key,*,owner,policy,selected):
        """Exact current ready-task projection, not a reservation or grant.

        Dependency composition, new refs and automatic root advancement are
        deliberately not inferred from task acceptance in this first slice.
        """
        self.kernel.scope(owner,policy)
        oid,task_key=ident(oid),key(task_key)
        with self.kernel.transaction() as db:
            row=db.execute("SELECT project_id FROM project_objectives WHERE id=?",(oid,)).fetchone()
            require(row is not None,"objective_not_found")
            p=self.kernel.project(db,row[0],owner,policy)
            body,sha=registered_for_objective(db,row[0],oid,owner,policy.chat_id,self.kernel.journal.agent_id)
            require(p["scope_current"] and selected.get(p["alias"])==(
                    p["repository"],body["scope"]["repository_id"]),"gateway_project_route_mismatch")
            require(not paused(db,owner,policy.chat_id,body["alias"],body["repository"]),
                    "gateway_project_paused")
            from project_commitment_mapping import mapped
            require(not mapped(db,oid),"gateway_project_shared_origin")
            rev,tasks=TaskGraph._load(db,oid)
            task=tasks.get(task_key)
            fp=fingerprint(db,oid,task_key)
            require(task is not None and fp is not None,"gateway_project_task_not_ready")
            require(not task["depends_on"],"gateway_project_dependency_uncomposed")
            paths=task.get("gateway_paths")
            require(type(paths) is list and paths_valid(tuple(paths))
                    and set(paths)<=set(body["scope"]["paths"]),"gateway_project_task_scope")
            return dict(schema="project.gateway-task-preview.v1",scope_sha256=sha,
                project_id=row[0],objective_id=oid,task_key=task_key,graph_revision=rev,
                fingerprint=fp,owner=owner,chat=policy.chat_id,agent_id=body["agent_id"],
                generation=policy.generation,alias=body["alias"],repository=body["repository"],
                repository_id=body["scope"]["repository_id"],base=body["scope"]["base"],
                base_tree=body["scope"]["base_tree"],paths=paths,root_observed=False,
                execution_authorized=False)


def command(store,verb,arg,*,owner,policy,message_id,selected):
    from github_work import strict_object
    if verb=="gateway-scope":
        head,sep,raw=arg.partition("|")
        require(sep and len(raw)<=16000,"gateway_project_scope_syntax")
        sha=store.register(head.strip(),strict_object(raw.strip()),owner=owner,policy=policy,
                           message_id=message_id,selected=selected)
        return "Project Gateway scope recorded · "+sha+" · metadata only; no execution"
    if verb=="gateway-objective-scope":
        head,sep,raw=arg.partition("|")
        require(sep and len(raw)<=16000,"gateway_objective_scope_syntax")
        sha=store.register_objective(head.strip(),strict_object(raw.strip()),owner=owner,policy=policy,
                                     message_id=message_id,selected=selected)
        return "Objective Gateway scope recorded · "+sha+" · metadata only; no execution"
    if verb=="gateway-objective-scope-show":
        return canonical(store.show_objective(arg.strip(),owner=owner,policy=policy,selected=selected))
    require(verb=="gateway-scope-show","gateway_project_scope_syntax")
    return canonical(store.show(arg.strip(),owner=owner,policy=policy,selected=selected))
