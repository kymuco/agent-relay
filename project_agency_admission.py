"""NA-09.6c1: atomic task mission admission with parent authority.

No scheduler invokes admission automatically in this slice. Owner preview
and exact candidate admission are the bootstrap interface.
"""
import json
import time
from project_kernel import ident,require
from project_agency import HEX64,MISSION_LIMITS,RUNTIME_POLICY,permits_kind
from project_mission_fence import fingerprint,exists
from project_intent_cognition import digest
import project_standing_authority as standing_authority


def _parent(db,origin,kind='mission'):
    if not exists(db,"project_agency_grants") or not exists(db,"project_agency_debits"):
        return None
    row=db.execute("""SELECT g.body,g.revoked_at,d.seq,d.kind,d.opportunity,d.objective_id,
        d.created_at,g.objective_id,g.owner,g.chat
        FROM project_agency_grants g JOIN project_agency_debits d ON d.grant_id=g.id
        WHERE g.id=? AND d.id=?""",(origin.get("grant_id"),origin.get("debit_id"))).fetchone()
    if not row:
        return None
    g=json.loads(row[0])
    if (not permits_kind(g,kind)
            or digest(g)!=origin.get("grant_sha256") or g["id"]!=origin.get("grant_id")
            or row[3]!=kind or row[4]!=origin.get("opportunity")
            or row[5]!=g["objective"]["id"] or row[5]!=origin.get("objective_id")
            or row[7:]!=(row[5],g["owner"],g["chat"])
            or not standing_authority.parent_time_live(g,row[6])):
        return None
    # An exhausted parent may still authorize its already-debited children,
    # but no child can rely on a ledger that exceeds the original ceiling.
    for debit_kind,count in db.execute("""SELECT kind,count(*) FROM project_agency_debits
            WHERE grant_id=? GROUP BY kind""",(g["id"],)):
        if not permits_kind(g,debit_kind) or (not standing_authority.is_standing(g) and count>g["limits"][debit_kind]):
            return None
    if standing_authority.is_standing(g):
        from project_kernel import canonical
        if (row[0]!=canonical(g) or not standing_authority.receipt_valid(db,g)
                or not standing_authority.debit_valid(db,row[2],kind,row[6])):
            return None
    return g,row


def parent_reason(db,grant,now=None):
    origin=grant.get("agency_origin")
    if not isinstance(origin,dict):
        return "agency_parent_missing"
    parent=_parent(db,origin)
    if parent is None:
        return "agency_parent_missing"
    g,r=parent
    now=int(time.time()) if now is None else now
    if r[1] is not None:
        return "agency_parent_revoked"
    if not standing_authority.parent_time_live(g,now) or (standing_authority.is_standing(g)
            and (now<r[6] or not standing_authority.clock_valid(db,now))):
        return "agency_parent_deadline"
    if (grant["agent_id"]!=g["agent_id"] or grant["owner_user_id"]!=g["owner"]
            or grant["chat_id"]!=g["chat"] or grant["generation"]!=g["generation"]
            or grant["project"]!=g["project"]["alias"] or grant["repository"]!=g["project"]["repository"]
            or grant["expires_at"]>standing_authority.deadline(g,r[6],"mission") or grant["created_at"]<r[6]
            or grant["message_id"]!=(3<<61)+r[2]
            or grant["max_tasks"]!=1 or grant["max_worker_turns"]!=1 or grant["max_decisions"]!=12
            or grant["expires_at"]-grant["created_at"]>30*60
            or grant.get("scope")!="isolated_branches_only"
            or grant.get("execution_grant") is not True
            or grant["merge_allowed"] is not False or grant["peer_delegation_allowed"] is not False):
        return "agency_parent_scope"
    from project_agency_settlement import SETTLEMENT_POLICY
    from mission_finish import AUTO_COMPLETION
    from mission_auto_evidence import AUTO_EVIDENCE
    runtime=g.get("runtime_policy")
    if runtime!=origin.get("runtime_policy") or runtime not in (None,RUNTIME_POLICY):
        return "agency_runtime_authority"
    mode=g.get("settlement_policy")
    from project_gateway_scope import REMOTE_SETTLEMENT_POLICY, task_contract
    if (mode!=origin.get("settlement_policy") or mode not in (None,SETTLEMENT_POLICY,REMOTE_SETTLEMENT_POLICY)
            or (mode is None and (grant.get("completion_policy") is not None or grant.get("evidence_policy") is not None))
            or (mode is not None and (grant.get("completion_policy")!=AUTO_COMPLETION
                or grant.get("evidence_policy")!=AUTO_EVIDENCE))):
        return "agency_settlement_authority"
    if "gateway_scope_sha256" in g:
        try:
            if origin.get("gateway_contract")!=task_contract(db,g,origin["task_key"]):
                return "agency_gateway_task_contract"
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
            return "agency_gateway_task_contract"
    elif "gateway_contract" in origin:
        return "agency_gateway_authority"
    if not exists(db,"project_task_mission_bindings"):
        return "agency_binding_missing"
    b=db.execute("""SELECT objective_id,task_key,fingerprint FROM project_task_mission_bindings
        WHERE mission_id=?""",(grant["mission_id"],)).fetchone()
    if b!=(origin.get("objective_id"),origin.get("task_key"),origin.get("fingerprint")):
        return "agency_binding_missing"
    return None


def validate_creation(db,origin,request,owner,policy,now,agent_id,*,auto_completion=False,auto_evidence=False):
    """Only the same transaction's exact fresh debit may mint a child."""
    parent=_parent(db,origin)
    require(parent is not None,"agency_parent_missing")
    g,r=parent
    from project_agency_settlement import SETTLEMENT_POLICY
    runtime=g.get("runtime_policy")
    require(runtime==origin.get("runtime_policy") and runtime in (None,RUNTIME_POLICY)
        and (runtime is None or policy.agency_runtime_enabled),"agency_runtime_authority")
    mode=g.get("settlement_policy")
    from project_gateway_scope import REMOTE_SETTLEMENT_POLICY, route_live, task_contract
    remote="gateway_scope_sha256" in g
    require(mode==origin.get("settlement_policy")
        and mode in (None,SETTLEMENT_POLICY,REMOTE_SETTLEMENT_POLICY)
        and (mode==REMOTE_SETTLEMENT_POLICY)==remote
        and auto_completion is (mode is not None) and auto_evidence is (mode is not None)
        and (mode is None or (route_live(db,g,policy) if remote else
            request.project in policy.agency_evidence_projects)),"agency_settlement_authority")
    require(r[1] is None and g["created_at"]<=r[6]<=now and standing_authority.parent_time_live(g,now)
        and (not standing_authority.is_standing(g) or standing_authority.clock_valid(db,now))
        and now+request.minutes*60<=standing_authority.deadline(g,r[6],"mission") and request.minutes<=MISSION_LIMITS["max_minutes"]
        and g["owner"]==owner and g["chat"]==policy.chat_id and g["generation"]==policy.generation
        and g["agent_id"]==agent_id and request.project==g["project"]["alias"]
        and policy.projects.get(request.project)==g["project"]["repository"],"agency_parent_scope")
    require(not db.execute("""SELECT 1 FROM missions WHERE json_extract(grant_body,'$.agency_origin.debit_id')=?""",
        (origin["debit_id"],)).fetchone(),"agency_debit_used")
    from project_task_graph import TaskGraph
    rev,tasks=TaskGraph._load(db,origin["objective_id"])
    t=tasks.get(origin["task_key"])
    require(t is not None and ("gateway_paths" in t)==remote and rev==origin["graph_revision"]
        and fingerprint(db,origin["objective_id"],origin["task_key"])==origin["fingerprint"]
        and t["description"]==request.goal and tuple(t["criteria"])==request.criteria,
        "agency_task_contract")
    require((origin.get("gateway_contract")==task_contract(db,g,origin["task_key"])) if remote
            else "gateway_contract" not in origin,"agency_gateway_task_contract")
    if remote:
        from project_task_results import requires_reconciliation
        require(not requires_reconciliation(db,origin["objective_id"],origin["gateway_contract"]),
                "historical_effect_reconciliation_required")
    expected=digest(dict(schema="project.mission.opportunity.v1",objective_id=origin["objective_id"],
        task_key=origin["task_key"],fingerprint=origin["fingerprint"]))
    require(expected==origin["opportunity"],"agency_opportunity")
    require(0<r[2]<(1<<61),"agency_source_capacity")
    # Separate namespace from human (<2^62) and ordinary shared origins.
    return (3<<61)+r[2]


class AgencyAdmission:
    def __init__(self,discovery,missions):
        self.discovery=discovery
        self.agency=discovery.agency
        self.kernel=self.agency.kernel
        self.missions=missions
        require(missions.journal.path==self.kernel.journal.path
            and missions.journal.agent_id==self.kernel.journal.agent_id,"agency_journal_mismatch")

    def admit(self,gid,opportunity,context_sha,*,owner,policy,automatic=False):
        from mission_state import MissionRequest
        self.kernel.scope(owner,policy)
        require(policy.project_agency_enabled and policy.execution_enabled,"agency_execution_disabled")
        require(isinstance(opportunity,str) and HEX64.fullmatch(opportunity)
            and isinstance(context_sha,str) and HEX64.fullmatch(context_sha),"agency_digest")
        with self.kernel.transaction(write=True) as db:
            row=self.agency._row(db,ident(gid))
            require(row is not None and row[2:4]==(owner,policy.chat_id),"agency_not_found")
            now=int(self.missions.clock())
            self.missions._refresh(db,policy,now)
            v=self.discovery.evaluate(db,gid,policy,now=now,automatic=automatic)
            c=v["candidate"]
            require(c is not None and c["kind"]=="mission" and c["opportunity"]==opportunity
                and c["context_sha256"]==context_sha,"agency_candidate_stale")
            g=json.loads(row[4])
            debit=self.agency.reserve(db,gid,"mission",opportunity,policy,now=now)
            require(debit is not None,"agency_debit_denied")
            oid=v["objective_id"]
            rev,tasks=self.discovery.graph._load(db,oid)
            t=tasks[c["task_key"]]
            origin=dict(grant_id=gid,grant_sha256=digest(g),debit_id=debit["id"],
                objective_id=oid,task_key=t["key"],fingerprint=c["fingerprint"],
                graph_revision=rev,opportunity=opportunity,context_sha256=context_sha)
            if "gateway_contract" in c:
                origin["gateway_contract"]=c["gateway_contract"]
            if g.get("runtime_policy") is not None:
                origin["runtime_policy"]=g["runtime_policy"]
            auto=g.get("settlement_policy") is not None
            if auto:
                origin["settlement_policy"]=g["settlement_policy"]
            # Leave a one-second guard for the next clock read in create.
            minutes=min(MISSION_LIMITS["max_minutes"],(debit["deadline"]-now-1)//60)
            require(minutes>=1,"agency_deadline_too_close")
            request=MissionRequest(g["project"]["alias"],minutes,12,1,1,t["description"],tuple(t["criteria"]))
            m=self.missions.create(request,owner_user_id=owner,message_id=None,policy=policy,
                arm_cognition=True,admission_preview=True,execution_grant=True,arm_review=True,
                integration=True,autonomous=True,auto_completion=auto,auto_evidence=auto,
                _agency_db=db,_agency_origin=origin)
            mid=m["mission_id"]
            db.execute("INSERT INTO project_mission_links VALUES (?,?,?)",(mid,oid,now))
            db.execute("INSERT INTO project_task_mission_bindings VALUES (?,?,?,?,?)",
                (mid,oid,t["key"],c["fingerprint"],rev))
            require(parent_reason(db,m,int(self.missions.clock())) is None,"agency_parent_not_live")
            # A ready, independently scoped single-file task already contains
            # the concrete instruction and acceptance criteria. Reuse it rather
            # than pay for another model to paraphrase it. Consume the existing
            # proposal slot and record its actual Host provenance. Dispatch,
            # scope validation, Developer and verification remain unchanged.
            if (automatic and standing_authority.is_standing(g)
                    and len((origin.get("gateway_contract") or {}).get("paths",[]))==1
                    and 0<len(m["goal"])<=1600):
                from capability_registry import BY_ACTION
                args=dict(project=m["project"],task=m["goal"],delegation="direct")
                if BY_ACTION["start_work"].valid_arguments(args):
                    decision=dict(action="propose_task",
                        reason="Host direct task: reused the admitted project task verbatim; no planning model call.",
                        task=m["goal"])
                    require(db.execute("""UPDATE mission_cognition
                        SET state='observed',claimed_at=?,ended_at=?,decision_body=?
                        WHERE mission_id=? AND state='ready'""",
                        (m["created_at"],m["created_at"],json.dumps(decision,ensure_ascii=False),mid)).rowcount==1,
                        "agency_direct_task_missing")
                    m=self.missions._with_cognition(db,m)
            return m


def command(admission,arg,*,owner,policy):
    words=arg.split()
    require(len(words)==3,"agency_admission_syntax")
    m=admission.admit(*words,owner=owner,policy=policy)
    return "Native mission grant recorded · "+m["mission_id"]+" · task bound; execution not observed"
