"""AR4a: private owner-scoped activity snapshot, never admission or disclosure.

One read-only journal transaction. The caller must supply authenticated
owner/policy/Host agent identity; this is not an authentication endpoint.
No network, model calls, scheduling, new grants or journal refresh.
"""
import sqlite3

from mission_authority import valid as worker_authority_valid
from mission_state import MissionStore
from project_kernel import ident,require
from project_mission_fence import paused,reason as mission_reason
from project_task_results import terminal_context,RESULT_LIMIT

SCHEMA="project.activity-view.v1"

# Stable presentation vocabulary, not a new lifecycle or scheduler.
# state, human-readable summary, next condition, possible owner attention.
WAIT={
    "planning_pending":("waiting","Preparing next steps","planning_settles",False),
    "active_mission_settlement_pending":("waiting","An existing result is awaiting settlement","mission_settles",False),
    "native_mission_slot_busy":("waiting","Work slot is occupied","mission_slot_available",False),
    "human_intent_unresolved":("waiting","Direction is being clarified","intent_settles",False),
    "rolling_capacity_unavailable":("waiting","Activity capacity reached","capacity_available",False),
    "historical_effect_reconciliation_required":("blocked","Previous effect needs reconciliation","authorized_reconciliation_or_direction",True),
    "gateway_task_route_not_admitted":("blocked","Required protected route unavailable","valid_route_or_direction",True),
    "gateway_route_unavailable":("blocked","Protected route unavailable","valid_route_or_direction",True),
    "continuous_evidence_unavailable":("blocked","Required evidence route unavailable","valid_evidence_route",True),
    "continuous_plan_not_admitted":("blocked","No current admitted plan","valid_plan_or_direction",True),
    "planning_context_limit":("blocked","Planning context exceeds its limit","bounded_context_or_direction",True),
    "planning_recovery_capacity_unavailable":("waiting","Planning recovery capacity unavailable","capacity_or_direction",False),
    "settled_replanning_capacity_unavailable":("waiting","No capacity for the next planning step","capacity_or_direction",False),
    "no_new_planning_signal":("idle","No new planning signal","new_valid_work_or_direction",False),
    "no_ready_tasks":("idle","No eligible new work","new_valid_work_or_direction",False),
    "ready_tasks_already_attempted":("idle","Available work has already been attempted","new_valid_work_or_direction",False),
    "no_eligible_budget":("waiting","No eligible activity capacity","valid_authority_or_capacity",True),
    "continuous_authority_absent":("blocked","Continuous admission is not enabled","explicit_authority",True),
    "active_mission_not_live":("waiting","Stored work is awaiting lifecycle settlement","mission_settles",False),
    "paused":("paused","Activity paused","authorized_owner_control",False),
    "revoked":("stopped","Activity authority revoked","new_explicit_authority",False),
    "expired":("stopped","Activity authority expired","new_explicit_authority",False),
    "exhausted":("stopped","No remaining admission budget","new_explicit_authority",False),
    "generation_changed":("stopped","Previous activity authority is no longer current","new_explicit_authority",False),
    "scope_changed":("blocked","Activity scope changed","valid_scope_or_direction",True),
    "runtime_disabled":("stopped","Automatic activity is disabled","authorized_owner_control",False),
    "agency_disabled":("stopped","Project activity is disabled","authorized_owner_control",False),
    "clock_invalid":("unavailable","Activity clock is inconsistent","valid_clock",True),
}
READY={"ready_task":"mission","ready_task_continuation":"mission",
       "new_planning_signal":"plan","planning_failure_recovery":"plan"}


def _status(v,code,*,candidate=None,automatic=False):
    if code in READY and isinstance(candidate,dict) and candidate.get("kind")==READY[code]:
        state,summary,condition,attention=("ready","Next step available",
            "host_admission" if automatic else "manual_admission",not automatic)
    elif code in WAIT and candidate is None:
        state,summary,condition,attention=WAIT[code]
    else:
        code="unrecognized_activity_state"
        state,summary,condition,attention=("unavailable","Activity state unavailable",
            "valid_snapshot",False)
    v.update(state=state,reason=code,summary=summary,next_condition=condition,
             owner_attention="may_be_needed" if attention else "not_indicated")
    return v


def _assessment(item):
    a=item.get("assessment")
    if a is None:
        return "unassessed"
    state=a.get("state")
    if state in ("failed","discarded","interrupted"):
        return state
    if state in ("ready","claimed"):
        return "pending"
    if state!="observed":
        return "unknown"
    statuses={x.get("status") for x in a.get("criteria",[])}
    if not statuses or not statuses<={"satisfied","unsatisfied","partial","unknown"}:
        return "unknown"
    for s in ("unsatisfied","partial","unknown","satisfied"):
        if s in statuses:
            return s
    return "unknown"


def _latest_result(db,oid,p,owner,chat,agent_id):
    history=terminal_context(db,oid,p,owner,chat,agent_id)
    for item in (history or {}).get("items",[]):
        # This projection deliberately supports only the exact remote
        # evidence lanes; unsupported local/legacy results remain unknown.
        a=item.get("artifact")
        r=item.get("remote_result")
        if a and a.get("effect")=="observed" and a.get("verification")=="passed":
            source=a
            acceptance="not_accepted"
        elif (r and item.get("lifecycle")=="completed" and item.get("completion_sha256")
              and r.get("integrated_into_base") is False):
            source=r
            acceptance="accepted"
        else:
            continue
        return dict(head_sha=source["head_sha"],branch=source["branch"],
            verification="passed",evidence_kind="workflow_status_only",
            assessment=_assessment(item),acceptance=acceptance,
            integration="isolated_at_observation",current_remote_state="unknown",
            observed_lifecycle=item["lifecycle"],semantic_certification=False)
    return None


def _active(db,grant,p,policy,now):
    """Return only the exact selected grant's child, never another objective."""
    row=db.execute("""SELECT m.mission_id,m.grant_body,m.status,m.ended_at,m.end_reason
        FROM missions m JOIN project_mission_links l ON l.mission_id=m.mission_id
        JOIN project_task_mission_bindings b ON b.mission_id=m.mission_id
        WHERE m.status='active' AND l.objective_id=? AND b.objective_id=?
        AND json_extract(m.grant_body,'$.agency_origin.grant_id')=?""",
        (grant["objective"]["id"],grant["objective"]["id"],grant["id"])).fetchone()
    if not row:
        return None,None
    m=MissionStore._row(row[1:])
    origin=m.get("agency_origin") or {}
    require(m["mission_id"]==row[0] and m["agent_id"]==grant["agent_id"]
        and m["owner_user_id"]==grant["owner"] and m["chat_id"]==grant["chat"]
        and m["project"]==p["alias"] and m["repository"]==p["repository"]
        and origin.get("objective_id")==grant["objective"]["id"]
        and origin.get("grant_id")==grant["id"],"activity_child_scope")
    if (not policy.execution_enabled or m["generation"]!=policy.generation
            or not worker_authority_valid(m) or m.get("execution_grant") is not True
            or not m["created_at"]<=now<m["expires_at"] or mission_reason(db,m,now)
            or db.execute("SELECT 1 FROM mission_renewals WHERE mission_id=?",(row[0],)).fetchone()):
        return None,"active_mission_not_live"
    if "gateway_contract" in origin:
        from project_gateway_scope import live_child
        if live_child(db,m,policy,now) is None:
            return None,"active_mission_not_live"
    elif origin.get("settlement_policy") and p["alias"] not in policy.agency_evidence_projects:
        return None,"active_mission_not_live"
    m=MissionStore._with_cognition(db,m)
    d=(m.get("dispatch") or {}).get("state")
    goal=m.get("remote_goal") or m.get("goal_evaluation") or {}
    completion=m.get("completion_attempt") or {}
    cognition=(m.get("cognition") or {}).get("state")
    if (d=="interrupted" or completion.get("state") in ("blocked","interrupted")
            or goal.get("state") in ("failed","interrupted","discarded")
            or (d is None and cognition in ("failed","interrupted","discarded"))):
        stage="settlement_pending"
    elif completion.get("state")=="claimed":
        stage="acceptance_pending"
    elif goal.get("state")=="observed":
        stage="assessment_observed"
    elif goal.get("state")=="claimed":
        stage="assessment_reserved"
    elif d=="returned":
        stage="result_returned"
    elif d=="bound":
        stage="worker_bound"
    elif d=="reserved":
        stage="dispatch_reserved"
    elif d is None and cognition=="claimed":
        stage="cognition_reserved"
    elif d is None and cognition in ("ready","observed",None):
        stage="admitted"
    else:
        return None,"active_mission_not_live"
    return dict(task_key=origin["task_key"],stage=stage,execution_observed=False),None


def activity_view(discovery,gid,*,owner,policy,agent_id):
    """Internal private snapshot. Caller owns authentication and delivery."""
    kernel=discovery.kernel
    kernel.scope(owner,policy)
    require(isinstance(agent_id,str) and agent_id==kernel.journal.agent_id,"activity_agent_scope")
    require(discovery.agency.kernel is kernel and discovery.planner.kernel is kernel,
            "activity_journal_scope")
    with kernel.transaction() as db:
        db.execute("PRAGMA query_only=ON")
        row=discovery.agency._row(db,ident(gid))
        require(row is not None and row[2:4]==(owner,policy.chat_id),"agency_not_found")
        p,o=discovery.agency._objective(db,row[1],owner,policy,writable=True)
        now=int(kernel.clock())
        v=dict(schema=SCHEMA,agent_id=agent_id,objective=o["goal"],project=p["title"],
            observed_at=now,authority_state="unknown",current_work=None,
            latest_verified_result=None,result_history_limit=RESULT_LIMIT,
            execution_authorized=False,semantic_certification=False)
        try:
            a=discovery.agency._view(db,row,policy,now)
            g=a["grant"]
            require(g["agent_id"]==agent_id and g["project"]["id"]==p["id"],
                    "activity_grant_scope")
            v["authority_state"]=a["state"]
            v["latest_verified_result"]=_latest_result(db,o["id"],p,owner,policy.chat_id,agent_id)
            if not policy.project_agency_enabled:
                return _status(v,"agency_disabled")
            state=a["state"]
            if state in ("live","exhausted") and paused(db,owner,policy.chat_id,p["alias"],p["repository"]):
                return _status(v,"paused")
            if state not in ("live","exhausted"):
                return _status(v,state)
            work,why=_active(db,g,p,policy,now)
            if why:
                return _status(v,why)
            if work:
                v["current_work"]=work
                v.update(state="working",reason="admitted_child",summary="Work admitted; stage recorded",
                         next_condition="existing_child_progress_or_settlement",
                         owner_attention="not_indicated")
                return v
            if state=="exhausted":
                return _status(v,state)
            automatic=a["dispatch_implemented"] is True
            opportunity=discovery.evaluate(db,gid,policy,now=now,automatic=automatic)
            return _status(v,opportunity["reason"],candidate=opportunity["candidate"],automatic=automatic)
        except (sqlite3.Error,ValueError,KeyError,TypeError,AttributeError,IndexError,RecursionError):
            # No partial artifact or raw exception leaves a contradictory view.
            v.update(authority_state="unknown",current_work=None,latest_verified_result=None)
            return _status(v,"unrecognized_activity_state")
