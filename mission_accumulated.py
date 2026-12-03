"""NA-07.6.3.4.1: exact accumulated evidence, not goal certification."""
from __future__ import annotations

import re

from mission_continuation import digest
from mission_autonomous import AUTONOMOUS_GRANT, _verified_history, native_admissions_valid


def autonomous_accumulated_checkpoint(mission):
    """Bind an automatic second result to the original immutable admission.

    Ignore the latest review itself when hashing evidence, so claim/debit and
    completion do not change the checkpoint. Never infer semantic completion.
    """
    if (not mission or mission.get("status")!="active"
            or mission.get("autonomous_grant")!=AUTONOMOUS_GRANT
            or mission.get("execution_grant") is not True
            or mission.get("admission_preview") is not True
            or mission.get("base_required") is not True
            or mission.get("scope")!="isolated_branches_only"
            or mission.get("merge_allowed") is not False
            or mission.get("peer_delegation_allowed") is not False
            or mission.get("renewal") or mission.get("continuation_preview")
            or mission.get("integration_branch")!="agentrelay/"+mission["agent_id"]+"/mission-"+mission["mission_id"]):
        return None
    ledger=_verified_history(mission,require_latest_review=False)
    if ledger is None or len(ledger)<2:
        return None
    if len(ledger)>2:
        if not native_admissions_valid(mission,ledger):
            return None
        last=ledger[-1]
        history=ledger[:-1]+[{**last,"review":None}]
        return dict(mission_id=mission["mission_id"],generation=mission["generation"],
            repository=mission["repository"],branch=last["branch"],event_id=last["event_id"],
            work_id=last["work_id"],head_sha=last["result"]["commit_sha"],authority="autonomous_grant",
            task_no=last["task_no"],evidence_sha256=digest({"history":history,
                "integration":mission["integration"],"grant":mission["autonomous_grant"],
                "goal":mission["goal"],"criteria":mission["criteria"]}))
    first,last=ledger
    candidate=mission.get("autonomous_dispatch") or {}
    second=mission.get("second_task") or {}
    if (last.get("authority")!="autonomous_grant" or last.get("admission")!=candidate
            or second.get("message_id")!=mission["message_id"]
            or first.get("result")!=mission.get("work_result")
            or last.get("result")!=second.get("result")
            or candidate.get("schema_version")!=1
            or candidate.get("outcome")!="eligible_preview"
            or candidate.get("reason")!="requires_fresh_remote_and_dispatch_admission"
            or candidate.get("execution_enabled") is not False or candidate.get("remote_checked") is not False
            or candidate.get("task_no")!=2
            or candidate.get("mission_id")!=mission["mission_id"]
            or candidate.get("generation")!=mission["generation"]
            or candidate.get("expires_at")!=mission["expires_at"]
            or candidate.get("repository")!=mission["repository"]
            or candidate.get("branch")!=last["branch"]
            or candidate.get("base_sha")!=last["base_sha"]
            or candidate.get("previous_event_id")!=first["event_id"]
            or candidate.get("previous_work_id")!=first["work_id"]
            or candidate.get("decision")!=last["decision"]
            or candidate.get("grant_sha256")!=digest(mission["autonomous_grant"])
            or candidate.get("history_sha256")!=digest([first])
            or candidate.get("proposal_sha256")!=last["proposal_sha256"]):
        return None
    identity={k:v for k,v in candidate.items() if k not in (
        "schema_version","outcome","reason","execution_enabled","remote_checked","proposal_sha256")}
    if digest(identity)!=candidate["proposal_sha256"]:
        return None
    budget=candidate.get("budget") or {}
    if (any(budget.get(k)!=mission[k] for k in ("max_tasks","max_worker_turns","max_decisions"))
            or budget.get("used_tasks")!=1 or budget.get("used_worker_turns")!=1
            or budget.get("used_decisions")!=mission["used_decisions"]-mission.get("goal_evaluation_used_decisions",0)-int(bool((last.get("review") or {}).get("recovery")))-int(
                (last.get("review") or {}).get("claimed_at") is not None)):
        return None
    from mission_semantic_repair import transition
    if bool(candidate.get("semantic_repair")) != ((mission.get("semantic_repair") or {}).get("task_no")==2):
        return None
    if candidate.get("semantic_repair") and not transition(mission,first,last):
        return None
    history=[first,{**last,"review":None}]
    return dict(mission_id=mission["mission_id"],generation=mission["generation"],
        repository=mission["repository"],branch=last["branch"],event_id=last["event_id"],
        work_id=last["work_id"],head_sha=last["result"]["commit_sha"],authority="autonomous_grant",
        evidence_sha256=digest({"history":history,"integration":mission["integration"],
            "grant":mission["autonomous_grant"],"goal":mission["goal"],"criteria":mission["criteria"]}))


def accumulated_checkpoint(mission):
    """Bind both distinct results and the verified two-commit lineage.

    This stage only handles returned, lineage-verified second tasks.
    Failed verification of the second commit remains for recovery.
    """
    if not mission or mission.get("status") != "active" or mission.get("execution_grant") is not True:
        return None
    if mission.get("autonomous_grant"):
        return autonomous_accumulated_checkpoint(mission)
    i = mission.get("integration") or {}
    first = mission.get("work_result") or {}
    d = mission.get("dispatch") or {}
    second = mission.get("second_task") or {}
    last = second.get("result") or {}
    review = mission.get("review") or {}
    preview = mission.get("continuation_preview") or {}
    proposal = preview.get("result") or {}
    lineage = i.get("lineage") or []
    turns = mission.get("worker_turns") or []
    if (mission.get("base_required") is not True or i.get("lineage_state") != "verified"
            or i.get("state") not in ("observed_head","needs_review")
            or i.get("repository") != mission["repository"]
            or i.get("branch") != mission.get("integration_branch")
            or len(lineage) != 2 or len(turns) != 2
            or any(t != {"turn_no":n,"state":"report_returned"} for n,t in enumerate(turns,1))
            or mission.get("used_tasks") != 2 or mission.get("used_worker_turns") != 2
            or review.get("state") != "observed" or review.get("event_id") != first.get("event_id")
            or preview.get("state") != "observed" or proposal.get("outcome") != "eligible_preview"
            or proposal.get("proposal_sha256") != second.get("proposal_sha256")
            or proposal.get("base_sha") != first.get("commit_sha")
            or proposal.get("event_id") != first.get("event_id")
            or (proposal.get("decision") or {}).get("task") != second.get("task")):
        return None
    for result, dispatch, proof in ((first,d,lineage[0]),(last,second,lineage[1])):
        sha = result.get("commit_sha")
        if (dispatch.get("state") != "returned"
                or dispatch.get("work_status") != result.get("work_status")
                or result.get("work_status") not in ("completed","needs_review")
                or result.get("mission_id") != mission["mission_id"]
                or result.get("repository") != mission["repository"]
                or result.get("project") != mission["project"]
                or result.get("branch") != i["branch"] or dispatch.get("branch") != i["branch"]
                or result.get("work_id") != dispatch.get("work_id")
                or result.get("proposal_sha256") != dispatch.get("proposal_sha256")
                or not isinstance(result.get("event_id"),str)
                or result.get("remote_verified") is not True or result.get("lineage_status") != "verified"
                or not isinstance(sha,str) or not re.fullmatch(r"[0-9a-f]{40}",sha)
                or proof.get("commit_sha") != sha or proof.get("work_id") != result.get("work_id")
                or (result.get("lineage") or {}).get("parent_sha") != proof.get("parent_sha")
                or (result.get("lineage") or {}).get("tree_sha") != proof.get("tree_sha")):
            return None
    if (lineage[0]["parent_sha"] != i.get("initial_base_sha")
            or lineage[1]["parent_sha"] != first["commit_sha"]
            or second.get("base_sha") != first["commit_sha"]
            or first["commit_sha"] == last["commit_sha"]
            or first["event_id"] == last["event_id"] or first["work_id"] == last["work_id"]
            or second.get("event_id") != last["event_id"]
            or i.get("event_id") != last["event_id"] or i.get("work_id") != last["work_id"]
            or i.get("head_sha") != last["commit_sha"]):
        return None
    return dict(mission_id=mission["mission_id"],generation=mission["generation"],
                repository=mission["repository"],branch=i["branch"],
                event_id=last["event_id"],work_id=last["work_id"],head_sha=last["commit_sha"],
                evidence_sha256=digest({"first":first,"second":last,"integration":i,
                    "initial_decision":mission["cognition"]["decision"],"review":review,
                    "preview":preview,"task":second["task"],"goal":mission["goal"],
                    "criteria":mission["criteria"]}))
