"""NA-09.6d2: bounded autonomous settlement, never a completion shortcut."""
from mission_auto_evidence import next_lane,enabled,readiness,contract_within_limit
from mission_goal_state import goal_candidate,retry_reason
from mission_goal_evaluation import build_contract
from mission_finish import finish_candidate

SETTLEMENT_POLICY=dict(schema_version=1,mode="bounded_native_evidence_and_settlement",
    source_reads=1,fallback_unittest_runs=1,scope_reads=1,completion_attempts=1,
    replay_interrupted=False,semantic_repair=False)


def _pending(m):
    # Do not interpret an incomplete claim as evidence of a terminal outcome.
    for name in ("cognition","review","goal_evaluation","completion_attempt",
                 "scope_evidence","continuation_preview","accumulated_review"):
        if (m.get(name) or {}).get("state")=="claimed":
            return True
    for name in ("recoveries","verification_recoveries","regression_evidence","project_snapshots",
                 "source_evidence","test_evidence"):
        if any(r.get("state") in ("ready","claimed") for r in m.get(name,[])):
            return True
    return False


def remote_stopped_reason(m,policy):
    from project_gateway_scope import child_contract
    c=child_contract(m)
    if (c is None or not policy.project_agency_enabled or not policy.execution_enabled
            or (m["project"],m["repository"],c["repository_id"]) not in policy.agency_gateway_projects
            or _pending(m)):
        return None
    ev=m.get("remote_evidence") or {}
    goal=m.get("remote_goal") or {}
    if any(x.get("state")=="claimed" for x in (ev,goal)):
        return None
    cognition=m.get("cognition") or {}
    dispatch=m.get("dispatch") or {}
    if not dispatch:
        if cognition.get("state") in ("failed","interrupted","discarded"):
            return "agency_remote_initial_unavailable"
        if cognition.get("state")=="observed" and (cognition.get("decision") or {}).get("action") in ("wait","escalate","propose_finish"):
            return "agency_remote_initial_stop"
        return None
    if dispatch.get("state")=="interrupted":
        return "agency_remote_dispatch_interrupted"
    if dispatch.get("state")!="returned" or not m.get("work_result"):
        return None
    review=m.get("review") or {}
    from mission_remote_goal import DIRECT_ASSESSMENT
    if goal.get("assessment_mode")==DIRECT_ASSESSMENT:
        # The durable direct claim owns the semantic lane. It does not create
        # a Review decision, nor can its failure authorize another model call.
        if review.get("state")!="ready":
            return None
    else:
        if review.get("state") in ("failed","interrupted","discarded"):
            return "agency_remote_review_unavailable"
        if review.get("state")!="observed":
            return None
        action=(review.get("decision") or {}).get("action")
        if action in ("wait","escalate","propose_task"):
            return "agency_remote_review_stop"
        if action!="propose_finish":
            return None
    if (m.get("completion_attempt") or {}).get("state") in ("blocked","interrupted"):
        return "agency_remote_completion_unavailable"
    if ev.get("state") in ("unavailable","discarded","interrupted"):
        return "agency_remote_evidence_unavailable"
    if goal.get("state") in ("failed","discarded","interrupted"):
        return "agency_remote_assessment_unavailable"
    if goal.get("state")=="observed" and (not goal.get("criteria")
            or any(x["status"]!="satisfied" for x in goal["criteria"])):
        return "agency_remote_criteria_not_satisfied"
    return None


def stopped_reason(m,policy,now):
    """Only conclusive stops; ambiguous readiness stays live until deadline."""
    if m and m.get("status")=="active" and "gateway_contract" in (m.get("agency_origin") or {}):
        return remote_stopped_reason(m,policy)
    if (not m or m["status"]!="active" or not policy.project_agency_enabled
            or not policy.execution_enabled or m["project"] not in policy.agency_evidence_projects
            or (m.get("agency_origin") or {}).get("settlement_policy")!=SETTLEMENT_POLICY
            or not enabled(m) or _pending(m)):
        return None
    c=m.get("cognition") or {}
    d=m.get("dispatch") or {}
    if not d:
        if c.get("state") in ("failed","interrupted","discarded"):
            return "agency_settled_initial_unavailable"
        if c.get("state")=="observed" and (c.get("decision") or {}).get("action") in ("wait","escalate","propose_finish"):
            return "agency_settled_initial_stop"
        return None
    if d.get("state")=="interrupted":
        return "agency_settled_dispatch_interrupted"
    if d.get("state")!="returned" or not m.get("work_result"):
        return None
    review=m.get("review") or {}
    if review.get("state") in ("failed","interrupted","discarded"):
        return "agency_settled_review_unavailable"
    if review.get("state")!="observed":
        return None
    action=(review.get("decision") or {}).get("action")
    if action in ("wait","escalate"):
        return "agency_settled_review_stop"
    if action=="propose_task" and (m["used_tasks"]>=m["max_tasks"]
            or m["used_worker_turns"]>=m["max_worker_turns"]):
        return "agency_settled_child_budget"
    if action!="propose_finish":
        return None
    attempt=m.get("completion_attempt") or {}
    if attempt.get("state") in ("blocked","interrupted"):
        return "agency_settled_completion_unavailable"
    goal=m.get("goal_evaluation") or {}
    if goal.get("state") in ("failed","interrupted","discarded"):
        if retry_reason(m,policy,automatic=True):
            return None
        return "agency_settled_assessment_unavailable"
    if goal.get("state")=="observed":
        ev=goal.get("evaluation")
        if not ev or ev.get("all_satisfied") is not True:
            return "agency_settled_criteria_not_satisfied"
        if finish_candidate(m,policy,owner=m["owner_user_id"],mode="automatic",idle=True,now=now) is None:
            return "agency_settled_completion_preconditions"
        return None
    if goal:
        return None
    lane,why=next_lane(m,policy,now,artifact_projects=policy.agency_evidence_projects,
        test_projects=policy.agency_evidence_projects)
    if lane:
        return None
    if why in ("source_attempt_not_observed","test_attempt_not_passed","scope_attempt_not_observed"):
        return "agency_settled_"+why
    if readiness(m)=="ready" and not contract_within_limit(build_contract(m)):
        return "agency_settled_assessment_context_limit"
    # No usable stopping checkpoint might still be waiting for lineage,
    # regression, snapshot, or result observation. Do not guess.
    return None
