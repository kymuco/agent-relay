"""NA-07.7.3: read-only completion admission preview; never a finish ticket."""
from __future__ import annotations

import json

from mission_continuation import digest
from mission_goal_state import goal_candidate
from mission_goal_evaluation import parse_evaluation, GoalEvaluationError
from mission_manifest import build_manifest
from mission_snapshot import read_head
from mission_regression import sha


def local_preview(mission,policy,*,owner_user_id,idle,now,completion_only=False):
    """Revalidate the saved assessment; do not trust stored counts or flags alone."""
    checks={}
    def check(key,ok):
        checks[key]="pass" if ok else "blocked"
        return ok
    m=mission or {}
    a=m.get("goal_evaluation") or {}
    r=a.get("evaluation") or {}
    request=a.get("request") or {}
    owner=check("owner",bool(m and owner_user_id==m.get("owner_user_id")
                           and owner_user_id in policy.owners))
    expired=bool(completion_only and m.get("status")=="expired"
        and m.get("end_reason")=="deadline_reached"
        and type(m.get("ended_at")) is int and m["ended_at"]>=m.get("expires_at",now+1)
        and m["ended_at"]<=now and m.get("expires_at",now+1)<=now)
    live=check("live_grant",bool(m and (m.get("status")=="active" or expired)
        and policy.execution_enabled and m.get("generation")==policy.generation
        and m.get("chat_id")==policy.chat_id and policy.projects.get(m.get("project"))==m.get("repository")
        and m.get("created_at",now+1)<=now
        and (expired or now<m.get("expires_at",now))))
    check("executor_idle",idle is True)
    # No new model call, grant change or replay. This is the same admission
    # identity as the completed evaluation, including its charged decision.
    # Structural revalidation only: never reactivate the expired grant.
    structural={**m,"status":"active"} if expired else m
    cp=goal_candidate(structural,policy,claimed=True) if owner and live else None
    check("verified_stopping_checkpoint",cp is not None)
    post=request.get("post_goal_authority")
    post_identity=None
    if post:
        from mission_post_goal import completed_assessment
        post_identity=completed_assessment(m,policy,owner_user_id,now) if owner and live and expired else None
        check("post_goal_authority_and_evidence",post_identity is not None)
    assessment_time_valid=bool(post_identity) if post else (
        type(a.get("ended_at")) is int and a["ended_at"]<m.get("expires_at",0))
    request_matches=bool(cp and (request=={**cp,"post_goal_authority":post} if post else request==cp))
    bound=check("evaluation_identity",bool(cp and a.get("state")=="observed"
        and a.get("claimed_at") is not None and a.get("ended_at") is not None
        and m["created_at"]<=a["claimed_at"]<=a["ended_at"]<=now
        and assessment_time_valid
        and type(m.get("goal_evaluation_used_decisions")) is int
        and 1<=m["goal_evaluation_used_decisions"]<=2
        and m["goal_evaluation_used_decisions"]==1+sum(
            x["claimed_at"] is not None for x in m.get("goal_evaluation_history",[]))
        and request_matches and r))
    normalized=None
    if bound:
        try:
            payload={k:r[k] for k in ("schema_version","manifest_sha256","contract_sha256","criteria")}
            normalized=parse_evaluation(json.dumps(payload,ensure_ascii=False),m)
        except (GoalEvaluationError,KeyError,TypeError,ValueError):
            pass
    valid=check("evaluation_schema_and_digest",bool(normalized and normalized==r))
    check("all_criteria_satisfied",bool(valid and normalized["all_satisfied"]))
    manifest=build_manifest(m) if owner and m else None
    check("manifest_consistency",bool(manifest and manifest["consistency"]=="consistent"
                                      and not manifest["conflicts"]))
    check("manifest_coverage",bool(manifest and manifest["coverage"]=="observed" and not manifest["gaps"]))
    if m.get("test_evidence"):
        from mission_test_evidence import current_bundle as current_test_bundle
        tests=current_test_bundle(m)
        check("test_rerun_consistency",bool(tests and
            tests["observation"]["execution"]["status"]=="passed"))
    # The original grant is intentionally immutable. This stage has no
    # completion-authority admission implementation.
    checks["formal_finish_authority"]="blocked"
    local_ok=all(v=="pass" for k,v in checks.items() if k!="formal_finish_authority")
    identity=None
    if local_ok:
        identity=dict(mission_id=m["mission_id"],generation=m["generation"],
            repository=cp["repository"],branch=cp["branch"],head_sha=cp["head_sha"],
            manifest_sha256=cp["manifest_sha256"],contract_sha256=cp["contract_sha256"],
            intent_sha256=cp["intent_sha256"],evaluation_sha256=r["evaluation_sha256"],
            grant_sha256=digest(m["autonomous_grant"]),request_sha256=digest(request),
            expires_at=m["expires_at"],used_decisions=m["used_decisions"],
            used_tasks=m["used_tasks"],used_worker_turns=m["used_worker_turns"])
        if post_identity:
            identity["post_goal"]=post_identity
    return dict(schema_version=1,checks=checks,local_ready=local_ok,identity=identity,
        observed_head=None,observed_at=None,technical_ready=False,formal_finish_authorized=False,
        execution_authorized=False,outcome="blocked",
        reason="formal_finish_not_authorized" if local_ok else "local_preconditions_blocked")


def observe_preview(initial,*,current,permitted,clock,reader=None):
    """One bounded GET and a fresh local recheck. No durable authority or lock."""
    if not initial["local_ready"]:
        return initial
    result={**initial,"checks":dict(initial["checks"])}
    cp=initial["identity"]
    def discard():
        result["checks"]["remote_head"]="unknown"
        result["checks"]["checkpoint_recheck"]="blocked"
        result["reason"]="grant_or_checkpoint_changed"
        return result
    if not permitted():
        return discard()
    reader=reader or read_head
    observed=reader(cp["repository"],cp["branch"],permitted=permitted)
    stamp=int(clock())
    after=current()
    if (not permitted() or not after["local_ready"] or after["identity"]!=cp
            or ("post_goal" not in cp and stamp>=cp["expires_at"])):
        return discard()
    result["checks"]["checkpoint_recheck"]="pass"
    if not sha(observed):
        result["checks"]["remote_head"]="unknown"
        result["reason"]="remote_head_unavailable"
        return result
    result["observed_head"]=observed
    result["observed_at"]=stamp
    if observed!=cp["head_sha"]:
        result["checks"]["remote_head"]="blocked"
        result["reason"]="remote_head_mismatch"
        return result
    result["checks"]["remote_head"]="pass"
    result["technical_ready"]=True
    # Even a successful preview is not reusable as a write/finish permission.
    result["reason"]="formal_finish_not_authorized"
    return result


def completion_status(p):
    lines=["Completion Admission Preview · "+p["outcome"]+" · "+p["reason"],
           "Technical readiness: "+("ready" if p["technical_ready"] else "not_ready")]
    for k,v in p["checks"].items():
        lines.append(k+": "+v)
    cp=p["identity"]
    if cp:
        lines.extend(["Expected HEAD: "+cp["head_sha"],
                      "Manifest: "+cp["manifest_sha256"],
                      "Evaluation: "+cp["evaluation_sha256"]])
    lines.append("Observed HEAD: "+(p["observed_head"] or "not_confirmed"))
    if p["observed_at"] is not None:
        from datetime import datetime, timezone
        lines.append("Observed at: "+datetime.fromtimestamp(p["observed_at"],timezone.utc).isoformat())
    lines.append("Preview only · историческое наблюдение, не блокировка HEAD. Формальное завершение и исполнение не разрешены.")
    return "\n".join(lines)
