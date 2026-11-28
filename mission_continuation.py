"""NA-07.6.3.2: deterministic continuation preview, never execution authority."""
from __future__ import annotations

import hashlib
import json
import re

from mission_admission import evaluate_admission
from mission_cognition import parse_decision


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,
                        separators=(",",":")).encode("utf-8")).hexdigest()


def checkpoint(mission):
    """Exact first-task lineage, terminal result, and observed review."""
    if not mission or mission.get("status") != "active":
        return None
    i = mission.get("integration") or {}
    r = mission.get("work_result") or {}
    d = mission.get("dispatch") or {}
    review = mission.get("review") or {}
    lineage = i.get("lineage") or []
    sha = i.get("head_sha")
    if (mission.get("execution_grant") is not True or mission.get("base_required") is not True
            or i.get("state") not in ("observed_head","needs_review")
            or i.get("lineage_state") != "verified"
            or not isinstance(sha,str) or not re.fullmatch(r"[0-9a-f]{40}",sha)
            or not lineage or lineage[-1]["commit_sha"] != sha
            or lineage[-1]["work_id"] != i.get("work_id")
            or lineage[-1]["parent_sha"] != i.get("initial_base_sha")
            or r.get("lineage_status") != "verified" or r.get("remote_verified") is not True
            or r.get("commit_sha") != sha or r.get("mission_id") != mission["mission_id"]
            or r.get("repository") != mission["repository"]
            or r.get("project") != mission["project"]
            or i.get("repository") != mission["repository"]
            or i.get("branch") != mission.get("integration_branch")
            or r.get("branch") != i.get("branch") or d.get("branch") != i.get("branch")
            or r.get("work_id") != i.get("work_id") or d.get("work_id") != i.get("work_id")
            or r.get("proposal_sha256") != d.get("proposal_sha256")
            or r.get("event_id") != i.get("event_id") or review.get("event_id") != i.get("event_id")
            or not isinstance(i.get("event_id"),str)
            or d.get("state") != "returned" or d.get("work_status") != r.get("work_status")
            or r.get("work_status") not in ("completed","needs_review")
            or review.get("state") != "observed"):
        return None
    try:
        decision = parse_decision(json.dumps(review.get("decision"),ensure_ascii=False))
    except (ValueError,TypeError):
        return None
    if decision["action"] not in ("propose_task","escalate"):
        return None
    return dict(mission_id=mission["mission_id"],repository=mission["repository"],
                project=mission["project"],branch=i["branch"],base_sha=sha,
                event_id=i["event_id"],previous_work_id=i["work_id"],
                review_sha256=digest(decision),review_action=decision["action"],
                result_sha256=digest(r),generation=mission["generation"])


def remaining(mission, *, replan=False):
    # Keep at least one decision for the result of any future execution.
    return (mission["used_decisions"] + int(replan) < mission["max_decisions"]
            and mission["used_tasks"] < mission["max_tasks"]
            and mission["used_worker_turns"] < mission["max_worker_turns"])


def evaluate_continuation(mission, attempt, decision, facts, *, remote_matches, checked_at):
    """No side effects. The preview is historical, not a reusable write ticket."""
    def result(outcome,reason,**extra):
        return dict(schema_version=1,outcome=outcome,reason=reason,
                    execution_enabled=False,**extra)
    expected = checkpoint(mission)
    if expected is None or expected != attempt["checkpoint"]:
        return result("deny","checkpoint_changed")
    if not remaining(mission):
        return result("deny","budget_exhausted")
    if remote_matches is not True:
        return result("deny","remote_head_not_confirmed")
    base = evaluate_admission(mission,decision,facts)
    if base is None:
        return result("deny","executor_busy")
    if base["outcome"] != "eligible_preview":
        return result(base["outcome"],base["reason"])
    normalized = parse_decision(json.dumps(decision,ensure_ascii=False))
    if normalized["task"] == mission["cognition"]["decision"]["task"]:
        return result("deny","identical_previous_task")
    identity = dict(checkpoint=expected,decision=normalized,
                    owner_message_id=attempt["message_id"],expires_at=mission["expires_at"])
    return result("eligible_preview","verified_dependency_and_budget",
                  repository=expected["repository"],branch=expected["branch"],
                  base_sha=expected["base_sha"],event_id=expected["event_id"],
                  previous_work_id=expected["previous_work_id"],remote_checked_at=checked_at,
                  proposal_sha256=digest(identity),decision=normalized)
