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
        items.append(result)
    return dict(total=count,items=items,authority="none")
