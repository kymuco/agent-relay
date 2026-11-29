"""NA-07.6.3.4.4.4.2: durable observed commit and untrusted report.

This is evidence, not a dispatch ticket, test result, or recovery permission.
Keep it outside the historical task-ledger digest so old admissions remain valid.
"""
from __future__ import annotations

import json

from mission_continuation import digest

STAGES = {
    "mission commit lineage": "commit_lineage",
    "artifact declarations": "artifact_declarations",
    "verification admission": "verification_admission",
    "mission artifact accumulation": "mission_artifact_accumulation",
    "verified result checkpoint": "result_checkpoint",
    "GitHub CI observation": "ci_observation",
    "local workspace preparation": "workspace_preparation",
    "local test execution": "local_execution",
    "artifact registration": "artifact_registration",
    "final evidence": "final_evidence",
}
ERROR_TYPES = {"ValueError":"invalid_value","OSError":"io_error",
               "TimeoutError":"timeout","RuntimeError":"runtime_error",
               "OperationalError":"storage_error","IntegrityError":"storage_error"}


def initialize_post_commit(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mission_post_commits (
        mission_id TEXT NOT NULL, work_id INTEGER NOT NULL, task_no INTEGER NOT NULL,
        checkpoint_body TEXT NOT NULL, checkpoint_sha256 TEXT NOT NULL,
        PRIMARY KEY(mission_id,work_id), UNIQUE(mission_id,task_no))""")
    db.execute("""CREATE TABLE IF NOT EXISTS mission_post_commit_failures (
        mission_id TEXT NOT NULL, work_id INTEGER NOT NULL, stage TEXT NOT NULL,
        reason TEXT NOT NULL, observed_at INTEGER NOT NULL,
        PRIMARY KEY(mission_id,work_id))""")


def build_checkpoint(grant, ledger, work_id, branch, identity, report, now):
    """Validate report declarations, not their truth; bind to one exact task."""
    from github_work import parse_developer
    if not isinstance(report,dict) or report.get("status")!="ready":
        return None
    try:
        parsed=parse_developer(json.dumps(report,ensure_ascii=False),
                               expected_repo=grant["repository"],expected_branch=branch)
    except (TypeError,ValueError):
        return None
    if parsed.commit_sha!=identity["sha"] or not ledger:
        return None
    task=ledger[-1]
    if (task["work_id"]!=work_id or task["branch"]!=branch or task["state"]!="bound"
            or task["base_sha"]!=identity["parents"][0]
            or task["worker_attempts"]!=[{"turn_no":task["task_no"],"state":"report_returned"}]):
        return None
    previous=ledger[-2]["result"] if len(ledger)>1 else None
    if task["task_no"]>1 and (not previous or previous.get("commit_sha")!=task["base_sha"]
            or previous.get("remote_verified") is not True or previous.get("lineage_status")!="verified"):
        return None
    clean=dict(status=parsed.status,repository=parsed.repository,branch=parsed.branch,
               commit_sha=parsed.commit_sha,summary=parsed.summary,
               verification=parsed.verification,artifacts=parsed.artifacts or [])
    return dict(schema_version=1,mission_id=grant["mission_id"],task_no=task["task_no"],
                work_id=work_id,project=grant["project"],repository=grant["repository"],
                branch=branch,proposal_sha256=task["proposal_sha256"],generation=grant["generation"],
                grant_sha256=digest(grant),parent_sha=identity["parents"][0],
                commit_sha=identity["sha"],tree_sha=identity["tree"],observed_at=now,
                predecessor_event_id=previous["event_id"] if previous else None,
                predecessor_result_sha256=digest(previous) if previous else None,
                developer_report=clean)


def read_post_commits(db, mission_id):
    rows=db.execute("""SELECT p.checkpoint_body,p.checkpoint_sha256,f.stage,f.reason,f.observed_at
        FROM mission_post_commits p LEFT JOIN mission_post_commit_failures f
          ON p.mission_id=f.mission_id AND p.work_id=f.work_id
        WHERE p.mission_id=? ORDER BY p.task_no""",(mission_id,)).fetchall()
    result=[]
    for body,checksum,stage,reason,at in rows:
        cp=json.loads(body)
        if digest(cp)!=checksum:
            raise ValueError("post commit checkpoint digest mismatch")
        result.append(dict(checkpoint=cp,checkpoint_sha256=checksum,
            failure=dict(stage=stage,reason=reason,observed_at=at) if stage else None))
    return result


def post_commit_status(mission, task_no=None):
    """Read-only diagnostic; distinguish pre-upgrade lineage from a full checkpoint."""
    if not mission:
        return "Миссий пока нет."
    ledger=mission.get("task_ledger") or []
    if not ledger:
        return "Post-commit: задач пока нет."
    no=task_no if task_no is not None else ledger[-1]["task_no"]
    task=next((t for t in ledger if t["task_no"]==no),None)
    if not task:
        return "Post-commit: задача не найдена."
    proof=task.get("lineage") or {}
    item=next((p for p in mission.get("post_commits",[])
               if p["checkpoint"]["task_no"]==no),None)
    result=task.get("result") or {}
    original=(result.get("recovery") or {}).get("original_terminal") or result
    lines=[f"Post-commit · Task {no} · Work #{task['work_id'] or '-'}",
           f"Terminal: {task['state']} / {original.get('work_status') or task['work_status'] or '-'}"]
    if proof:
        lines.append("Observed commit: "+proof["commit_sha"])
        lines.append("Parent: "+proof["parent_sha"])
    if not item:
        lines.append("Checkpoint: legacy_lineage_only" if proof else "Checkpoint: absent")
        lines.append("Исходный отчёт не сохранён. Требуется явное разрешение legacy recovery.")
    else:
        cp=item["checkpoint"]
        lines.append("Checkpoint: durable · "+item["checkpoint_sha256"])
        plan=cp["developer_report"]["verification"] or {}
        lines.append("Developer plan (не проверка): "+str(plan.get("route","unspecified"))+
                     (" / "+plan["preset"] if plan.get("preset") else ""))
        lines.append("Деклараций Developer: "+str(len(cp["developer_report"]["artifacts"])))
        failure=item["failure"]
        if failure:
            lines.append("Failure: "+failure["stage"]+" / "+failure["reason"])
        if (result.get("lineage_status")=="verified" and result.get("commit_sha")==cp["commit_sha"]
                and task.get("work_status") in ("completed","needs_review")):
            lines.append("Result: bound · "+task["work_status"])
        else:
            lines.append("Result: verification/result binding incomplete.")
    for recovery in mission.get("verification_recoveries",[]):
        if recovery["task_no"]==no:
            lines.append("Verification recovery: "+recovery["state"]+" · "+(recovery["reason"] or "-"))
            execution=(recovery.get("evidence") or {}).get("execution") or {}
            if execution:
                lines.append(f"Recovery tests: {execution['status']} · {execution['tests_run']} · exit={execution['exit_code']}")
    lines.append("Историческое наблюдение; удалённый HEAD не перепроверялся. Новых разрешений нет.")
    return "\n".join(lines)
