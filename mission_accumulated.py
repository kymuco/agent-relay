"""NA-07.6.3.4.1: exact accumulated evidence, not goal certification."""
from __future__ import annotations

import re

from mission_continuation import digest


def accumulated_checkpoint(mission):
    """Bind both distinct results and the verified two-commit lineage.

    This stage only handles returned, lineage-verified second tasks.
    Failed verification of the second commit remains for recovery.
    """
    if not mission or mission.get("status") != "active" or mission.get("execution_grant") is not True:
        return None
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
