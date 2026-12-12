"""NA-09.6c2: exact planning candidate, debit and request in one transaction.

Existing planning lane handles the admitted request. Parent authority
is checked at both claim and return, independent of remaining budget.
"""
import json
import uuid

from project_kernel import canonical,ident,require
from project_agency import HEX64,RUNTIME_POLICY
from project_agency_admission import _parent
from project_mission_fence import exists,paused
from project_intent_cognition import digest
from project_opportunities import OpportunityDiscovery
from project_planning import MAX_PENDING
import project_standing_authority as standing_authority
import project_planning_recovery as recovery


def binding(db,rid):
    if not exists(db,"project_agency_plan_bindings"):
        return None
    r=db.execute("SELECT grant_id,debit_id,body FROM project_agency_plan_bindings WHERE request_id=?",(rid,)).fetchone()
    if r is None:
        return None
    origin=json.loads(r[2])
    require(origin["request_id"]==rid and (origin["grant_id"],origin["debit_id"])==r[:2],
        "agency_plan_binding_identity")
    return origin


def live(db,origin,c,policy,now):
    if not policy.project_agency_enabled or origin.get("request_id")!=c["id"]:
        return False
    parent=_parent(db,origin,"plan")
    if parent is None:
        return False
    g,r=parent
    ctx=c["context"]
    scope=ctx.get("gateway_scope")
    if "gateway_scope_sha256" in g:
        from project_gateway_scope import route_live
        if (not route_live(db,g,policy) or not isinstance(scope,dict)
                or scope.get("scope_sha256")!=g["gateway_scope_sha256"]):
            return False
    elif scope is not None:
        # A legacy local planning grant does not authorize protected source egress.
        return False
    runtime=g.get("runtime_policy")
    if runtime!=origin.get("runtime_policy") or runtime not in (None,RUNTIME_POLICY) or (
            runtime is not None and not policy.agency_runtime_enabled):
        return False
    if (r[1] is not None or not g["created_at"]<=r[6]<=now<standing_authority.deadline(g,r[6],"plan")
            or (standing_authority.is_standing(g) and not standing_authority.clock_valid(db,now))
            or c["agent_id"]!=g["agent_id"] or c["owner"]!=g["owner"]
            or c["chat"]!=g["chat"] or c["generation"]!=g["generation"]
            or c["message_id"]!=(3<<61)+r[2]
            or ctx["objective_id"]!=g["objective"]["id"]
            or ctx["goal"]!=g["objective"]["goal"] or ctx["criteria"]!=g["objective"]["criteria"]
            or any(ctx["project"].get(k)!=v for k,v in g["project"].items())
            or paused(db,g["owner"],g["chat"],g["project"]["alias"],g["project"]["repository"])):
        return False
    base=digest(OpportunityDiscovery._plan_signal(db,ctx["objective_id"],ctx))
    return (digest(ctx)==origin["context_sha256"] and (
        base==origin["opportunity"] or (
            origin["opportunity"]==recovery.retry_op(base)
            and recovery.basis(db,g,ctx,base) is not None)))


def invalidate_plans(db,now,*,grant_id=None,project_id=None):
    """Revoke queued/claimed children durably, including pause/resume races."""
    if not exists(db,"project_agency_plan_bindings"):
        return
    if grant_id is not None:
        where="b.grant_id=?"
        param=grant_id
    else:
        require(project_id is not None,"agency_plan_invalidate_scope")
        where="o.project_id=?"
        param=project_id
    db.execute("""UPDATE project_planning_requests SET state='stale',ended_at=?
        WHERE state IN ('queued','claimed') AND id IN (
            SELECT b.request_id FROM project_agency_plan_bindings b
            JOIN project_planning_requests p ON p.id=b.request_id
            JOIN project_objectives o ON o.id=p.objective_id WHERE """+where+")",(now,param))


def admit(discovery,gid,opportunity,context_sha,*,owner,policy,automatic=False):
    agency=discovery.agency
    kernel=agency.kernel
    kernel.scope(owner,policy)
    require(policy.project_agency_enabled,"agency_planning_disabled")
    require(isinstance(opportunity,str) and HEX64.fullmatch(opportunity)
        and isinstance(context_sha,str) and HEX64.fullmatch(context_sha),"agency_digest")
    with kernel.transaction(write=True) as db:
        row=agency._row(db,ident(gid))
        require(row is not None and row[2:4]==(owner,policy.chat_id),"agency_not_found")
        now=int(kernel.clock())
        v=discovery.evaluate(db,gid,policy,now=now,automatic=automatic)
        c=v["candidate"]
        require(c is not None and c["kind"]=="plan" and c["opportunity"]==opportunity
            and c["context_sha256"]==context_sha,"agency_candidate_stale")
        require(db.execute("SELECT count(*) FROM project_planning_requests WHERE state IN ('queued','claimed')").fetchone()[0]<MAX_PENDING,
            "planning_queue_full")
        g=json.loads(row[4])
        d=agency.reserve(db,gid,"plan",opportunity,policy,now=now)
        require(d is not None,"agency_debit_denied")
        seq=db.execute("SELECT seq FROM project_agency_debits WHERE id=?",(d["id"],)).fetchone()[0]
        require(0<seq<(1<<61),"agency_source_capacity")
        rid=uuid.uuid4().hex
        oid=v["objective_id"]
        origin=dict(request_id=rid,grant_id=gid,grant_sha256=digest(g),debit_id=d["id"],
            objective_id=oid,opportunity=opportunity,context_sha256=context_sha)
        if g.get("runtime_policy") is not None:
            origin["runtime_policy"]=g["runtime_policy"]
        db.execute("""INSERT INTO project_planning_requests
            (id,objective_id,owner,chat,message_id,generation,state,created_at)
            VALUES (?,?,?,?,?,?,'queued',?)""",(rid,oid,owner,policy.chat_id,(3<<61)+seq,policy.generation,now))
        db.execute("INSERT INTO project_agency_plan_bindings VALUES (?,?,?,?)",
            (rid,gid,d["id"],canonical(origin)))
        return rid


def command(discovery,arg,*,owner,policy):
    words=arg.split()
    require(len(words)==3,"agency_plan_admission_syntax")
    rid=admit(discovery,*words,owner=owner,policy=policy)
    return "Planning request admitted · "+rid+" · one budget debit; metadata only"
