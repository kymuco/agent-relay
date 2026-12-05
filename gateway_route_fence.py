"""SEC-02e1: sticky profile route protection, even with Gateway disabled.

Local journal only. No security claim against deletion/rollback of the
journal, another Host/profile, external credentials or unrelated CWA lanes.
There is deliberately no automatic downgrade or migration command.
"""
from contextlib import closing
from pathlib import Path
import re
import sqlite3
from types import MappingProxyType

from collaboration_protocol import decode,encode,manifest_digest,matches,DIGEST_RE
from capability_gateway import REPOSITORY

SCHEMA="gateway.route_fence.v1"
HISTORY=("gateway_authorities","mission_gateway_bindings","gateway_operations","mission_gateway_loops")


def _table(db,name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone() is not None


def _maps(projects):
    if not projects or len(projects)>16:
        raise ValueError("gateway_route_configuration")
    out={}
    for alias,value in projects.items():
        if (not isinstance(alias,str) or not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}",alias)
                or type(value) not in (tuple,list) or len(value)!=2
                or not matches(value[0],REPOSITORY) or type(value[1]) is not int
                or not 1<=value[1]<=2**63-1):
            raise ValueError("gateway_route_configuration")
        out[alias]=(value[0],value[1])
    if (len({repo.casefold() for repo,_ in out.values()})!=len(out)
            or len({num for _,num in out.values()})!=len(out)):
        raise ValueError("gateway_route_configuration")
    return out


def _read(db,agent_id):
    if db.execute("SELECT agent_id FROM identity WHERE slot=1").fetchone()!=(agent_id,):
        raise ValueError("gateway_route_journal_identity")
    old=None
    if _table(db,"gateway_route_fence"):
        row=db.execute("SELECT body,digest FROM gateway_route_fence WHERE slot=1").fetchone()
        if row is not None:
            body=decode(row[0])
            if (type(body) is not dict or set(body)!={"schema","agent_id","projects"}
                    or body["schema"]!=SCHEMA or body["agent_id"]!=agent_id
                    or type(body["projects"]) is not dict
                    or not matches(row[1],DIGEST_RE) or manifest_digest(body)!=row[1]):
                raise ValueError("gateway_route_fence_invalid")
            old=_maps(body["projects"])
    history=any(_table(db,t) and db.execute("SELECT 1 FROM "+t+" LIMIT 1").fetchone()
        for t in HISTORY)
    return old,history


def _check_history(db,selected):
    # Migrate only existing known repository identities. A legacy prototype
    # row is not a new grant, and must not disappear from protected scope.
    allowed=set(selected.values())
    for table in ("gateway_authorities","mission_gateway_bindings"):
        if not _table(db,table):
            continue
        for (raw,) in db.execute("SELECT body FROM "+table):
            obj=decode(raw)
            if table=="mission_gateway_bindings":
                obj=obj["grant"]
            if (obj["repository"],obj["repository_id"]) not in allowed:
                raise ValueError("gateway_history_scope_mismatch")
    if _table(db,"gateway_operations") and db.execute("""SELECT 1 FROM gateway_operations o
        LEFT JOIN gateway_authorities a ON a.authority_id=o.authority_id
        WHERE a.authority_id IS NULL OR o.repository_id!=a.repository_id OR o.branch!=a.branch
        LIMIT 1""").fetchone():
        raise ValueError("gateway_history_orphan_operation")
    if _table(db,"mission_gateway_loops") and db.execute("""SELECT 1 FROM mission_gateway_loops l
        LEFT JOIN mission_gateway_bindings b ON b.mission_id=l.mission_id
        WHERE b.mission_id IS NULL LIMIT 1""").fetchone():
        raise ValueError("gateway_history_orphan_loop")


def configure_route(host):
    """Run before serve, under the existing exclusive named profile lease."""
    runtime=host._gateway_runtime
    journal=host.events
    agent_id="bot-"+str(host.bot_id)
    if runtime is None:
        # WORK_ENABLED=off must not conceal previous protected activity.
        path=Path(str(host.config.work_state_file)+".events.sqlite3")
        if not path.exists():
            if path.is_symlink():
                raise ValueError("gateway_route_journal_unavailable")
            return MappingProxyType({})
        if path.is_symlink() or not path.is_file():
            raise ValueError("gateway_route_journal_unavailable")
        try:
            with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=0.1)) as db:
                old,history=_read(db,agent_id)
                if old is not None or history:
                    raise ValueError("gateway_route_required_on_restart")
        except (sqlite3.Error,KeyError,TypeError):
            raise ValueError("gateway_route_journal_unavailable") from None
        return MappingProxyType({})
    if not host.config.agent_profile or host.profile_lease is None or journal is None:
        raise ValueError("gateway_route_named_profile_required")
    selected=_maps(runtime.projects)
    if any(host.work_repos.get(alias)!=repo for alias,(repo,_) in selected.items()):
        raise ValueError("gateway_route_repository_mismatch")
    if any(alias not in selected and repo.casefold() in {name.casefold() for name,_ in selected.values()}
            for alias,repo in host.work_repos.items()):
        raise ValueError("gateway_route_alias_bypass")
    body=dict(schema=SCHEMA,agent_id=agent_id,projects=selected)
    try:
        with closing(journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            journal._check_identity(db)
            old,history=_read(db,agent_id)
            if old is not None and old!=selected:
                raise ValueError("gateway_route_downgrade_or_scope_change")
            if history:
                _check_history(db,selected)
            db.execute("""CREATE TABLE IF NOT EXISTS gateway_route_fence(
                slot INTEGER PRIMARY KEY CHECK(slot=1),body BLOB NOT NULL,digest TEXT NOT NULL)""")
            if old is None:
                db.execute("INSERT INTO gateway_route_fence VALUES (1,?,?)",
                    (encode(body),manifest_digest(body)))
    except (sqlite3.Error,KeyError,TypeError):
        raise ValueError("gateway_route_journal_unavailable") from None
    return MappingProxyType(selected)


def route_required(host,project,repository):
    # Immutable process projection of durable startup fence. Real Host
    # initializes it before serving; old test fixtures without it remain
    # legacy. Alias or repository name is sufficient to require the route.
    protected=vars(host).get("_gateway_required_projects",{})
    return (project in protected or any(name.casefold()==repository.casefold()
        for name,_ in protected.values()))
