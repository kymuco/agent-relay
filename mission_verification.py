"""NA-07.6.5.2: read-only exact-SHA verification and artifact history.

Derived from durable Host ledger records, not a fresh test or artifact read.
Never grant execution, update a checkpoint, or certify goal completion.
"""
from __future__ import annotations

from artifact_registry import bound_artifact_records
from github_ci import ci_record
from local_workspace import workspace_record
from local_execution import execution_record
from verification_routing import verification_record
from mission_continuation import digest
from mission_regression import sha


def _bound(mission, task, outer):
    if not isinstance(outer, dict):
        return None
    commit = outer.get("commit_sha")
    if (not sha(commit) or outer.get("remote_verified") is not True
            or any(outer.get(k) != mission.get(k) for k in ("mission_id", "repository", "project"))
            or any(outer.get(k) != task.get(k) for k in ("work_id", "event_id", "branch", "proposal_sha256"))):
        return None
    raw = outer.get("result")
    if (not isinstance(raw, dict) or raw.get("remote_verified") is not True
            or any(raw.get(k) != outer.get(k) for k in ("repository", "branch", "commit_sha"))):
        return None
    return raw


def _observation(mission, task, outer, provenance):
    raw = _bound(mission, task, outer)
    if raw is None:
        return dict(provenance=provenance, commit_sha=None, state="unknown",
                    source=outer.get("evidence_level") if isinstance(outer, dict) else None,
                    result_sha256=digest(outer) if isinstance(outer, dict) else None,
                    plan=None, ci=None, local=None, artifacts=[], artifact_metadata="unknown")
    commit = raw["commit_sha"]
    plan = verification_record(raw.get("verification"), commit)
    ci = ci_record(raw.get("ci"), commit)
    workspace = workspace_record(raw.get("workspace"), commit)
    local = execution_record(raw.get("execution"), workspace, commit)
    artifacts = bound_artifact_records(raw.get("artifacts"), raw["repository"], commit, ci, workspace, local)
    # Missing/invalid records are unknown, not proof of no artifacts.
    metadata = ("recorded" if artifacts else "unknown")
    return dict(provenance=provenance, commit_sha=commit, state="observed",
                source=outer.get("evidence_level"), result_sha256=digest(outer),
                plan={k:plan[k] for k in ("route","admission","admission_reason","preset") if k in plan} if plan else None,
                ci=ci, local=local, artifacts=artifacts, artifact_metadata=metadata)


def verification_history(mission):
    """Stable, bounded projection. Recovery overlay never erases the original."""
    if not mission:
        return []
    rows=[]
    required_paths=set()
    ledger=mission.get("task_ledger", [])
    for task in ledger:
        outer=task.get("result")
        recovery=(outer or {}).get("recovery") if isinstance(outer,dict) else None
        observations=[]
        if isinstance(recovery,dict):
            observations.append(_observation(mission,task,recovery.get("original_terminal"),"original_terminal"))
            effective=_observation(mission,task,outer,"verification_recovery")
        else:
            effective=_observation(mission,task,outer,"terminal")
        observations.append(effective)
        # Preserve other attempts, including failed/interrupted recovery, without
        # promoting their evidence to a verified terminal result.
        attempts=[]
        for attempt in mission.get("verification_recoveries", []):
            if attempt.get("task_no") != task["task_no"]:
                continue
            request=attempt.get("request") or {}
            attempts.append(dict(recovery_id=attempt.get("recovery_id"), state=attempt.get("state"),
                commit_sha=request.get("commit_sha"), reason=attempt.get("reason"),
                request_sha256=digest(request), evidence_sha256=digest(attempt["evidence"])
                if isinstance(attempt.get("evidence"),dict) else None))
        current={a["path"]:a for a in effective["artifacts"]
                 if a["source"]=="github_repository"}
        required_paths.update(path for path,a in current.items() if a["required"])
        continuity=[dict(path=path, state=(current[path]["status"] if path in current else "unknown"))
                    for path in sorted(required_paths)]
        head=(mission.get("integration") or {}).get("head_sha")
        rows.append(dict(task_no=task["task_no"], work_id=task.get("work_id"),
            event_id=task.get("event_id"), worker_attempts=task.get("worker_attempts",[]),
            work_status=task.get("work_status"), latest_task=task is ledger[-1],
            matches_recorded_head=bool(effective["commit_sha"] and effective["commit_sha"]==head),
            observations=observations, recovery_attempts=attempts, required_repository_artifacts=continuity))
    return rows


def compact_verification(mission):
    # The full ledger already supplies raw Host details. Keep this projection
    # bounded and free of model reports, URLs and filesystem paths.
    def compact(o):
        return dict(provenance=o["provenance"],commit_sha=o["commit_sha"],state=o["state"],
            source=o["source"],result_sha256=o["result_sha256"],plan=o["plan"],
            ci_status=(o["ci"] or {}).get("status","unknown"),
            local_status=(o["local"] or {}).get("status","unknown"),
            tests_run=(o["local"] or {}).get("tests_run"),
            artifact_metadata=o["artifact_metadata"],
            artifact_counts={s:sum(a["status"]==s for a in o["artifacts"]) for s in ("available","unavailable")})
    return [{**{k:r[k] for k in ("task_no","work_id","event_id","work_status","latest_task","matches_recorded_head")},
             "observations":[compact(o) for o in r["observations"]],
             "recovery_attempts":r["recovery_attempts"],
             "required_repository_artifacts":{s:sum(a["state"]==s for a in r["required_repository_artifacts"])
                for s in ("available","unavailable","unknown")}}
            for r in verification_history(mission)]


def verification_status(mission, task_no=None):
    if not mission:
        return "Миссий пока нет."
    lines=["Verification Continuity · сохранённые Host observations · exact SHA"]
    rows=verification_history(mission)
    if task_no is not None:
        rows=[r for r in rows if r["task_no"]==task_no]
    if not rows:
        lines.append("Свидетельств для задачи нет.")
    for r in rows:
        label="latest task" if r["latest_task"] else "historical task"
        lines.append(f"Task {r['task_no']} · {label} · {r['work_status'] or 'unknown'}")
        for o in r["observations"]:
            local=o["local"] or {}
            ci=o["ci"] or {}
            lines.append(f"  {o['provenance']} · {(o['commit_sha'] or '-')[:7]} · local: {local.get('status','unknown')} · CI: {ci.get('status','unknown')}")
            if local:
                lines.append(f"  tests: {local['tests_run']} · exit: {local['exit_code']}")
            lines.append(f"  artifacts: {sum(a['status']=='available' for a in o['artifacts'])} available / "
                         f"{sum(a['status']=='unavailable' for a in o['artifacts'])} unavailable · {o['artifact_metadata']}")
            if task_no is not None:
                for a in o["artifacts"][:8]:
                    locator=a.get("path") or a.get("name") or ""
                    identity=a.get("git_blob_sha") or a.get("sha256") or a.get("digest") or "-"
                    lines.append(f"  {a['source']} · {locator[:80]} · {a['status']} · {identity}")
                if o["result_sha256"]:
                    lines.append("  Result digest: "+o["result_sha256"])
        for a in r["recovery_attempts"]:
            lines.append(f"  Recovery: {a['state']}")
        counts={s:sum(a["state"]==s for a in r["required_repository_artifacts"]) for s in ("available","unavailable","unknown")}
        lines.append(f"  Required repo artifacts: {counts['available']} available / {counts['unavailable']} unavailable / {counts['unknown']} unknown")
    lines.append("Исторические результаты не переносятся на новый SHA. Метаданные не подтверждают текущую доступность, содержимое или актуальный HEAD.")
    # Telegram limit: full details available one task at a time.
    message="\n".join(lines)
    if len(message)>3900:
        return message[:3750]+"\n… /mission verification <номер задачи> для подробностей."
    return message
