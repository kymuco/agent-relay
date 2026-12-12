"""NA-09.6d1: task acceptance from exact Host completion, historical feedback.

Called inside MissionStore.finish_completion's transaction. Not an
alternative completion gate; no model result can invoke this directly.
"""
import json

from mission_continuation import digest as mission_digest
from mission_finish import read_completion
from mission_goal_state import read_goal
from project_kernel import require
from project_mission_fence import fingerprint,exists
from project_task_graph import TaskGraph

RESULT_LIMIT=6


def accept_completed(db,m,checksum,policy,now):
    """Project a newly Host-completed agency child into its exact task.

    Any mismatch aborts the surrounding completion transaction.
    Historical owner acceptance and old terminal contracts are not rewritten.
    """
    require(db.in_transaction,"task_result_transaction")
    origin=m["agency_origin"]
    mid=m["mission_id"]
    row=db.execute("SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
        (mid,)).fetchone()
    require(row is not None and row[1:]==("completed",now,"host_admitted_completion"),
        "task_result_lifecycle")
    grant=json.loads(row[0])
    require(grant.get("agency_origin")==origin,"task_result_origin")
    from project_agency_admission import parent_reason
    require(policy.project_agency_enabled and policy.execution_enabled
        and policy.generation==grant["generation"]
        and grant["owner_user_id"] in policy.owners and grant["chat_id"]==policy.chat_id
        and policy.projects.get(grant["project"])==grant["repository"]
        and parent_reason(db,grant,now) is None and grant["created_at"]<=now<grant["expires_at"],
        "task_result_authority")
    from project_mission_fence import paused
    require(not paused(db,grant["owner_user_id"],grant["chat_id"],grant["project"],grant["repository"]),
        "task_result_paused")
    record=read_completion(db,mid)
    remote="gateway_contract" in origin
    if remote:
        from project_gateway_scope import live_child
        c=live_child(db,grant,policy,now)
        require(c is not None and record is not None,"task_result_remote_authority")
        basis=record.get("remote_goal_basis") or {}
        admission=record.get("admission") or {}
        require(basis==admission.get("identity",{}).get("remote_goal")
            and basis.get("repository_id")==c["repository_id"]
            and basis.get("base_sha")==c["base"]["sha"]
            and basis.get("base_ref")==c["base"]["ref"]
            and basis.get("base_tree")==c["base_tree"]
            and admission.get("observed_head")==record["head_sha"]
            and all(admission.get("checks",{}).get(k)=="pass" for k in
                ("remote_evidence_identity","formal_finish_authority","remote_head","checkpoint_recheck")),
            "task_result_remote_evidence")
    require(record is not None and record["completion_sha256"]==checksum
        and record["mission_id"]==mid and record["completed_at"]==now
        and record["previous_status"]=="active"
        and record["completion_kind"]==("host_admitted_remote_model_assessment" if remote
                                        else "host_admitted_model_assessment")
        and record["semantic_certification"] is False
        and record["execution_authorized"] is False and record["merge_authorized"] is False
        and record["project"]==grant["project"] and record["repository"]==grant["repository"]
        and record["original_goal"]==grant["goal"] and record["original_criteria"]==grant["criteria"]
        and record["authority"]["original_grant_sha256"]==mission_digest(grant)
        and record["authority"]["owner_user_id"]==grant["owner_user_id"]
        and record["authority"]["chat_id"]==grant["chat_id"]
        and record["authority"]["generation"]==grant["generation"],
        "task_result_completion")
    e=record["evaluation"]
    require(e["all_satisfied"] is True and len(e["criteria"])==len(grant["criteria"])
        and all(x["status"]=="satisfied" for x in e["criteria"]),"task_result_criteria")
    oid,k=origin["objective_id"],origin["task_key"]
    require(db.execute("SELECT objective_id FROM project_mission_links WHERE mission_id=?",(mid,)).fetchone()==(oid,),
        "task_result_link")
    rev,tasks=TaskGraph._load(db,oid)
    t=tasks.get(k)
    require(t is not None and t["state"]=="open" and t["description"]==grant["goal"]
        and t["criteria"]==grant["criteria"] and fingerprint(db,oid,k)==origin["fingerprint"],
        "task_result_stale")
    provenance=dict(source="host_admitted_mission_completion",mission_id=mid,
        completion_sha256=checksum,evaluation_sha256=e["evaluation_sha256"],
        fingerprint=origin["fingerprint"],semantic_certification=False)
    if remote:
        provenance.update(evidence_kind="remote_workflow_status_only",head_sha=record["head_sha"],
                          branch=record["branch"],base_sha=basis["base_sha"],
                          scope_descriptor=basis["scope_descriptor"])
    patch=dict(base_revision=rev,ops=[dict(op="accept",key=k,reason="Host admitted bound mission completion")],
        result_admission=provenance)
    return TaskGraph.apply_patch(db,oid,patch,grant["owner_user_id"],grant["chat_id"],grant["message_id"],now)


def requires_reconciliation(db,oid,gateway):
    """A prior possible commit effect on the same frozen root is not a retry permit.

    Use the complete local operation history, not the bounded planner
    projection or a model-authored task description. Denial is conservative:
    even an unresolved submission needs reconciliation. The original paths
    are the maximum possible affected set. No new effect or acceptance.
    """
    from project_gateway_scope import child_contract
    if not exists(db,"gateway_operations"):
        return False
    rows=db.execute("""SELECT DISTINCT m.mission_id,m.grant_body,b.task_key,b.fingerprint
        FROM project_task_mission_bindings b JOIN missions m ON m.mission_id=b.mission_id
        JOIN gateway_operations o ON o.authority_id=m.mission_id
        WHERE b.objective_id=? AND m.status!='active'
        AND o.operation='commit_files' AND o.state IN ('submitted','observed','uncertain')
        LIMIT 257""",(oid,)).fetchall()
    if len(rows)>256:
        return True
    for mid,raw,key,fp in rows:
        try:
            m=json.loads(raw)
            old=child_contract(m)
            origin=m.get("agency_origin") or {}
            if (old is None or m["mission_id"]!=mid
                    or (origin.get("objective_id"),origin.get("task_key"),origin.get("fingerprint"))
                    !=(oid,key,fp)
                    or db.execute("SELECT objective_id FROM project_mission_links WHERE mission_id=?",
                                  (mid,)).fetchone()!=(oid,)):
                return True
            if (old["repository_id"]==gateway["repository_id"]
                    and old["base"]["sha"]==gateway["base"]["sha"]
                    and old["base_tree"]==gateway["base_tree"]
                    and set(old["paths"]) & set(gateway["paths"])):
                return True
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
            return True
    return False


def historical_artifact(db,*,mission_id,objective_id,task_key,fingerprint_value):
    """Project exact, previously observed Gateway evidence, not live authority.

    A terminal noncompletion does not erase its isolated result. Missing or
    inconsistent local evidence never becomes a verified artifact. The caller
    has already established the original project/owner/chat/agent scope.
    """
    import sqlite3
    from mission_state import MissionStore
    from mission_remote_acquisition import read as read_acquisition
    from mission_remote_evidence import read_checkpoint
    from project_gateway_scope import child_contract
    try:
        row=db.execute("SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                       (mission_id,)).fetchone()
        if not row or row[1]=="active":
            return None
        m=MissionStore._with_cognition(db,MissionStore._row(row))
        origin=m.get("agency_origin") or {}
        if ((origin.get("objective_id"),origin.get("task_key"),origin.get("fingerprint"))
                !=(objective_id,task_key,fingerprint_value)
                or db.execute("SELECT objective_id FROM project_mission_links WHERE mission_id=?",
                              (mission_id,)).fetchone()!=(objective_id,)):
            return None
        scope=child_contract(m)
        if scope is None:
            return None
        observed=read_acquisition(db,mission_id)
        if not observed or observed["state"]!="observed":
            return None
        cp=read_checkpoint(db,m)
        if cp is None or cp!=observed["request"]:
            return None
        s=cp["source_request"]
        if (s["mission_id"]!=mission_id or s["repository"]!=m["repository"]
                or cp["repository_id"]!=scope["repository_id"]
                or s["parent_sha"]!=scope["base"]["sha"]):
            return None
        review=m.get("review") or {}
        action=(review.get("decision") or {}).get("action")
        if action not in ("wait","escalate","propose_task","propose_finish"):
            action=None
        # Only the old completion projection can establish task acceptance;
        # do not infer it from green CI or a positive model assessment.
        return dict(source="host_revalidated_historical_artifact",
            head_sha=s["commit_sha"],tree_sha=s["commit_tree"],
            repository_id=cp["repository_id"],branch=s["branch"],
            base_sha=s["parent_sha"],base_ref=scope["base"]["ref"],
            scope_sha256=scope["scope_sha256"],
            changed_paths=[x["path"] for x in cp["changed_paths"]],
            observation_sha256=observed["observation_sha256"],
            checkpoint_sha256=cp["checkpoint_sha256"],
            effect="observed",verification="passed",
            evidence_kind="workflow_status_only",
            acceptance="not_accepted",integration="isolated_at_observation",
            current_remote_state="unknown",review_action=action,
            review_state=review.get("state"),
            execution_authorized=False,semantic_certification=False)
    except (sqlite3.Error,ValueError,TypeError,KeyError,AttributeError,IndexError,RecursionError):
        return None


def terminal_context(db,oid,p,owner,chat,agent_id):
    """Bounded historical read model. No remote reads or lifecycle effects."""
    if not exists(db,"project_task_mission_bindings"):
        return None
    where="""FROM project_task_mission_bindings b JOIN missions m ON m.mission_id=b.mission_id
        WHERE b.objective_id=? AND m.status!='active'"""
    count=db.execute("SELECT count(*) "+where,(oid,)).fetchone()[0]
    if not count:
        return None
    rows=db.execute("""SELECT m.mission_id,b.task_key,b.fingerprint,m.grant_body,
        m.status,m.end_reason,m.ended_at """+where+" ORDER BY m.seq DESC LIMIT ?",(oid,RESULT_LIMIT)).fetchall()
    items=[]
    for mid,k,fp,raw,status,reason,ended in rows:
        g=json.loads(raw)
        require(g["mission_id"]==mid and g["owner_user_id"]==owner and g["chat_id"]==chat
            and g["agent_id"]==agent_id and g["project"]==p["alias"] and g["repository"]==p["repository"],
            "task_result_scope")
        goal=read_goal(db,mid)
        completion=read_completion(db,mid)
        result=dict(mission_id=mid,task_key=k,fingerprint=fp,lifecycle=status,end_reason=reason,
            ended_at=ended,source="host_recorded_historical_task_result",
            completion_sha256=completion["completion_sha256"] if status=="completed" and completion else None,
            assessment=None,semantic_certification=False)
        if goal:
            ev=goal["evaluation"]
            result["assessment"]=dict(state=goal["state"],reason=goal["reason"],
                contract_sha256=goal["request"].get("contract_sha256"),
                evaluation_sha256=ev.get("evaluation_sha256") if ev else None,
                criteria=[dict(criterion_id=x["criterion_id"],status=x["status"],
                    reason=x["reason"][:240]) for x in ev["criteria"][:8]] if ev else [],
                source="historical_model_assessment",authority="none")
        if "gateway_contract" in (g.get("agency_origin") or {}):
            from mission_remote_goal_state import summary
            remote=summary(db,mid)
            if remote:
                result["assessment"]=dict(state=remote["state"],reason=remote["reason"],
                    contract_sha256=remote["contract_sha256"],evaluation_sha256=remote["evaluation_sha256"],
                    criteria=remote["criteria"],source="historical_remote_model_assessment",authority="none")
            if status=="completed" and completion and completion["completion_kind"]=="host_admitted_remote_model_assessment":
                result["remote_result"]=dict(head_sha=completion["head_sha"],branch=completion["branch"],
                    evidence_kind="workflow_status_only",integrated_into_base=False)
            elif status!="completed":
                artifact=historical_artifact(db,mission_id=mid,objective_id=oid,
                    task_key=k,fingerprint_value=fp)
                if artifact is not None:
                    result["artifact"]=artifact
        items.append(result)
    return dict(total=count,items=items,authority="none")
