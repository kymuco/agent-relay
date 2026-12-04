"""NA-09.1: persistent local project identity, objectives and mission references.

Uses the existing profile EventJournal SQLite database. Metadata is not
an execution grant. No model, network, scheduler or MissionStore mutation.
"""
from contextlib import closing, contextmanager
import json
import re
import time
import uuid

ID = re.compile(r"[0-9a-f]{32}")
ALIAS = re.compile(r"[a-z][a-z0-9_-]{1,31}")
REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
LIMIT = 10


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def clean(value, maximum):
    require(isinstance(value,str) and 1<=len(value.strip())<=maximum
            and not any(ord(c)<32 or ord(c)==127 for c in value),"project_text")
    return value.strip()


def ident(value):
    require(isinstance(value,str) and ID.fullmatch(value),"project_identity")
    return value


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"))


class ProjectKernel:
    def __init__(self,journal,*,clock=time.time):
        self.journal=journal
        self.clock=clock
        with self.transaction(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS persistent_projects(
                id TEXT PRIMARY KEY,owner INTEGER NOT NULL,chat INTEGER NOT NULL,
                alias TEXT NOT NULL,repository TEXT NOT NULL,title TEXT NOT NULL,
                direction TEXT NOT NULL,created_at INTEGER NOT NULL,
                UNIQUE(owner,chat,alias))""")
            db.execute("""CREATE TABLE IF NOT EXISTS project_objectives(
                id TEXT PRIMARY KEY,project_id TEXT NOT NULL REFERENCES persistent_projects(id),
                goal TEXT NOT NULL,criteria TEXT NOT NULL,created_at INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS project_mission_links(
                mission_id TEXT PRIMARY KEY REFERENCES missions(mission_id),
                objective_id TEXT NOT NULL REFERENCES project_objectives(id),
                linked_at INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS project_changes(
                seq INTEGER PRIMARY KEY AUTOINCREMENT,chat INTEGER NOT NULL,
                message_id INTEGER NOT NULL,owner INTEGER NOT NULL,kind TEXT NOT NULL,
                request TEXT NOT NULL,result_id TEXT NOT NULL,created_at INTEGER NOT NULL,
                UNIQUE(chat,message_id))""")

    @contextmanager
    def transaction(self,*,write=False):
        with closing(self.journal._connect()) as db,db:
            db.row_factory=None
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            self.journal._check_identity(db)
            yield db

    @staticmethod
    def scope(owner,policy):
        require(type(owner) is int and owner>0 and owner in policy.owners
                and type(policy.chat_id) is int,"project_owner")

    def change(self,owner,policy,message_id,kind,request,apply):
        self.scope(owner,policy)
        require(type(message_id) is int and 0<message_id<1<<62,"project_source")
        body=canonical(request)
        with self.transaction(write=True) as db:
            prior=db.execute("""SELECT owner,kind,request,result_id FROM project_changes
                WHERE chat=? AND message_id=?""",(policy.chat_id,message_id)).fetchone()
            if prior:
                require(prior[:3]==(owner,kind,body),"project_source_conflict")
                return prior[3]
            now=int(self.clock())
            result=apply(db,now)
            db.execute("""INSERT INTO project_changes(chat,message_id,owner,kind,request,result_id,created_at)
                VALUES (?,?,?,?,?,?,?)""",(policy.chat_id,message_id,owner,kind,body,result,now))
            return result

    @staticmethod
    def project(db,pid,owner,policy,*,writable=False):
        row=db.execute("""SELECT id,alias,repository,title,direction,created_at
            FROM persistent_projects WHERE id=? AND owner=? AND chat=?""",
            (ident(pid),owner,policy.chat_id)).fetchone()
        require(row is not None,"project_not_found")
        p=dict(zip(("id","alias","repository","title","direction","created_at"),row))
        p["scope_current"]=policy.projects.get(p["alias"])==p["repository"]
        require(not writable or p["scope_current"],"project_scope_changed")
        return p

    def register(self,alias,title,direction,*,owner,policy,message_id):
        require(isinstance(alias,str) and ALIAS.fullmatch(alias),"project_alias")
        repo=policy.projects.get(alias)
        require(isinstance(repo,str) and REPO.fullmatch(repo),"project_repository")
        title,direction=clean(title,120),clean(direction,1200)
        request=dict(alias=alias,repository=repo,title=title,direction=direction)
        def apply(db,now):
            require(not db.execute("SELECT 1 FROM persistent_projects WHERE owner=? AND chat=? AND alias=?",
                (owner,policy.chat_id,alias)).fetchone(),"project_exists")
            pid=uuid.uuid4().hex
            db.execute("INSERT INTO persistent_projects VALUES (?,?,?,?,?,?,?,?)",
                (pid,owner,policy.chat_id,alias,repo,title,direction,now))
            return pid
        return self.change(owner,policy,message_id,"project_registered",request,apply)

    def objective(self,pid,goal,criteria,*,owner,policy,message_id):
        pid=ident(pid)
        goal=clean(goal,1200)
        require(isinstance(criteria,(tuple,list)) and 1<=len(criteria)<=8,"project_criteria")
        criteria=[clean(c,400) for c in criteria]
        def apply(db,now):
            self.project(db,pid,owner,policy,writable=True)
            oid=uuid.uuid4().hex
            db.execute("INSERT INTO project_objectives VALUES (?,?,?,?,?)",
                (oid,pid,goal,canonical(criteria),now))
            return oid
        return self.change(owner,policy,message_id,"objective_registered",
            dict(project_id=pid,goal=goal,criteria=criteria),apply)

    def link(self,oid,mid,*,owner,policy,message_id):
        oid,mid=ident(oid),ident(mid)
        def apply(db,now):
            row=db.execute("SELECT project_id FROM project_objectives WHERE id=?",(oid,)).fetchone()
            require(row is not None,"objective_not_found")
            from project_commitment_mapping import mapped
            require(not mapped(db,oid),"mapped_commitment_link_requires_native_origin")
            p=self.project(db,row[0],owner,policy,writable=True)
            mission=db.execute("SELECT grant_body FROM missions WHERE mission_id=?",(mid,)).fetchone()
            require(mission is not None,"mission_not_found")
            g=json.loads(mission[0])
            require(g.get("mission_id")==mid and g.get("agent_id")==self.journal.agent_id
                and g.get("owner_user_id")==owner and g.get("chat_id")==policy.chat_id
                and g.get("project")==p["alias"] and g.get("repository")==p["repository"],
                "mission_scope_mismatch")
            prior=db.execute("SELECT objective_id FROM project_mission_links WHERE mission_id=?",(mid,)).fetchone()
            if prior:
                require(prior[0]==oid,"mission_already_linked")
            else:
                db.execute("INSERT INTO project_mission_links VALUES (?,?,?)",(mid,oid,now))
            return mid
        return self.change(owner,policy,message_id,"mission_linked",
            dict(objective_id=oid,mission_id=mid),apply)

    def list(self,*,owner,policy):
        self.scope(owner,policy)
        with self.transaction() as db:
            ids=db.execute("""SELECT id FROM persistent_projects WHERE owner=? AND chat=?
                ORDER BY created_at DESC,id LIMIT ?""",(owner,policy.chat_id,LIMIT)).fetchall()
            count=db.execute("SELECT count(*) FROM persistent_projects WHERE owner=? AND chat=?",
                (owner,policy.chat_id)).fetchone()[0]
            return dict(total=count,projects=[self.project(db,pid,owner,policy) for pid, in ids])

    def show(self,pid,*,owner,policy):
        self.scope(owner,policy)
        with self.transaction() as db:
            p=self.project(db,pid,owner,policy)
            p["objective_count"]=db.execute("SELECT count(*) FROM project_objectives WHERE project_id=?",(pid,)).fetchone()[0]
            rows=db.execute("""SELECT id,goal,criteria,created_at FROM project_objectives
                WHERE project_id=? ORDER BY created_at DESC,id LIMIT ?""",(pid,LIMIT)).fetchall()
            p["objectives"]=[]
            for oid,goal,criteria,stamp in rows:
                links=db.execute("""SELECT l.mission_id,m.status,m.ended_at,m.end_reason
                    FROM project_mission_links l JOIN missions m ON m.mission_id=l.mission_id
                    WHERE l.objective_id=? ORDER BY linked_at DESC,l.mission_id LIMIT ?""",(oid,LIMIT)).fetchall()
                count=db.execute("SELECT count(*) FROM project_mission_links WHERE objective_id=?",(oid,)).fetchone()[0]
                p["objectives"].append(dict(id=oid,goal=goal,criteria=json.loads(criteria),created_at=stamp,
                    mission_count=count,missions=[dict(mission_id=mid,stored_status=status,ended_at=ended,end_reason=reason)
                        for mid,status,ended,reason in links]))
            return p


def command(kernel,verb,arg,*,owner,policy,message_id):
    """Explicit bootstrap UI. No implicit interpretation or authority."""
    args=dict(owner=owner,policy=policy)
    write=dict(**args,message_id=message_id)
    if verb=="help" and not arg:
        return ("Project Kernel (metadata only)\nregister alias | title | direction\n"
                "objective project_id | goal | criterion; criterion\n"
                "link objective_id mission_id\nlist\nshow project_id")
    if verb=="register":
        parts=arg.split("|")
        require(len(parts)==3,"project_syntax")
        pid=kernel.register(parts[0].strip(),parts[1],parts[2],**write)
        return "Project registered · "+pid+" · no execution"
    if verb=="objective":
        parts=arg.split("|")
        require(len(parts)==3,"project_syntax")
        oid=kernel.objective(parts[0].strip(),parts[1],parts[2].split(";"),**write)
        return "Objective recorded · "+oid+" · no execution"
    if verb=="link":
        parts=arg.split()
        require(len(parts)==2,"project_syntax")
        mid=kernel.link(*parts,**write)
        return "Mission reference recorded · "+mid+" · grant unchanged"
    if verb=="list" and not arg:
        view=kernel.list(**args)
        return "\n".join([f'Projects · {len(view["projects"])}/{view["total"]}']+
            [f'{p["id"]} · {p["alias"]} · {p["title"]}'+("" if p["scope_current"] else " · scope changed")
                for p in view["projects"]])
    if verb=="show":
        p=kernel.show(arg.strip(),**args)
        lines=[f'{p["title"]} · {p["id"]}',f'{p["alias"]} · {p["repository"]}',
            "Scope: "+("configured" if p["scope_current"] else "changed"),"Direction: "+p["direction"],
            f'Objectives (recorded, not assessed) · {len(p["objectives"])}/{p["objective_count"]}']
        for o in p["objectives"]:
            lines.extend([o["id"]+" · "+o["goal"],"Criteria: "+"; ".join(o["criteria"]),
                          f'Mission refs · {len(o["missions"])}/{o["mission_count"]} (stored status)'])
            lines.extend(m["mission_id"]+" · "+m["stored_status"] for m in o["missions"])
        return "\n".join(lines)
    raise ValueError("project_syntax")
