"""NA-07.5.3: bind durable Host evidence, not new execution authority."""
from __future__ import annotations

from work_feedback import TERMINAL, result_record


def matches_dispatch(event, grant, dispatch):
    p = event["payload"]
    return (p["status"] in TERMINAL and p.get("mission_id") == grant["mission_id"]
            and event["work_id"] == dispatch["work_id"]
            and p.get("project") == grant["project"]
            and p.get("repository") == grant["repository"]
            and p.get("branch") == dispatch["branch"])


def bind_result(event, grant, dispatch, snapshot=None):
    """Only exact terminal identity; prefer durable event evidence over history."""
    if not matches_dispatch(event, grant, dispatch):
        return None
    p = event["payload"]
    record = {
        "schema_version": 1, "mission_id": grant["mission_id"],
        "work_id": event["work_id"], "repository": grant["repository"],
        "project": grant["project"], "branch": dispatch["branch"],
        "proposal_sha256": dispatch["proposal_sha256"], "event_id": event["event_id"],
        "observed_at": event["occurred_at"], "work_status": p["status"],
        "remote_verified": p.get("remote_verified") is True,
        "commit_sha": p.get("commit_sha") if p.get("remote_verified") is True else "",
        "evidence_level": "event_only", "goal_evaluated": False,
    }
    evidence = p.get("mission_evidence")
    source = "terminal_event"
    if evidence is None and isinstance(snapshot, dict):
        if (snapshot.get("mission_id") == grant["mission_id"]
                and snapshot.get("id") == event["work_id"]
                and snapshot.get("repository") == grant["repository"]
                and snapshot.get("project") == grant["project"]
                and snapshot.get("branch") == dispatch["branch"]
                and snapshot.get("status") == p["status"]):
            evidence = {"result": snapshot.get("result"), "pending_count": snapshot.get("pending_count", 0)}
            source = "retained_work_snapshot"
    if not isinstance(evidence, dict):
        return record
    raw, pending = evidence.get("result"), evidence.get("pending_count")
    if type(pending) is not int or pending < 0:
        return record
    if raw is None:
        record.update(evidence_level=source, pending_count=pending, result=None)
        return record
    if not isinstance(raw, dict):
        return record
    result = result_record(raw, pending)
    # Never attach a different repository/branch or inflate a worker claim.
    if (result["repository"] != grant["repository"]
            or result["branch"] not in ("", dispatch["branch"])
            or result["remote_verified"] != record["remote_verified"]
            or (record["remote_verified"] and
                (result["branch"] != dispatch["branch"] or result["commit_sha"] != record["commit_sha"]))):
        return record
    record.update(evidence_level=source, pending_count=pending, result=result)
    return record
