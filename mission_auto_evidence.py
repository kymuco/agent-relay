"""NA-07.8.2.4.3: opt-in one-shot evidence acquisition before goal assessment.

No extra model decision, no new development, no post-expiry permission.
Native exact-SHA structured unittest results are reused without execution.
"""
from __future__ import annotations
import json
from mission_finish import AUTO_COMPLETION
from mission_autonomous import AUTONOMOUS_GRANT
from mission_source_evidence import current_bundle as source_bundle, candidate as source_candidate
from mission_test_evidence import current_bundle as test_bundle, candidate as test_candidate, checkpoint as test_checkpoint
from mission_scope_evidence import current_bundle as scope_bundle, candidate as scope_candidate
from mission_verification import verification_history
from mission_continuation import digest

AUTO_EVIDENCE=dict(schema_version=1,mode="before_goal",source_reads=1,
    fallback_unittest_runs=1,scope_reads=1,reuse_native_test_details=True,
    replay_interrupted=False,post_expiry=False)
MAX_CONTRACT_BYTES=220000


def enabled(m):
    return bool(m and m.get("evidence_policy")==AUTO_EVIDENCE
        and m.get("completion_policy")==AUTO_COMPLETION
        and m.get("autonomous_grant")==AUTONOMOUS_GRANT)


def native_test(m):
    """Use only the bound final verification record, not a worker report."""
    cp=test_checkpoint(m)
    if not cp:
        return None
    history=verification_history(m)
    o=history[-1]["observations"][-1]
    e=o["local"]
    if (o["state"]!="observed" or o["commit_sha"]!=cp["commit_sha"]
            or not e or e.get("status")!="passed" or e.get("preset")!="unittest"
            or e.get("commit_sha")!=cp["commit_sha"] or not e.get("test_details")
            or digest(e)!=cp["original_execution_sha256"]):
        return None
    return e


def test_provenance(m):
    # A recorded rerun must never be silently ignored in favor of a prior pass.
    if m.get("test_evidence"):
        r=test_bundle(m)
        return "rerun" if r and r["observation"]["execution"]["status"]=="passed" else None
    return "native" if native_test(m) else None


def readiness(m):
    """Historical evidence readiness, independent of whether a grant is live."""
    if not enabled(m):
        return "not_opted_in"
    source=source_bundle(m)
    if not source:
        return "source_not_ready"
    repair=m.get("semantic_repair")
    if repair and not set(repair["paths"]) <= {x["path"] for x in source["request"]["paths"]}:
        return "repair_source_coverage_incomplete"
    if not test_provenance(m):
        return "tests_not_ready"
    if not scope_bundle(m):
        return "scope_not_ready"
    return "ready"


def next_lane(m,policy,now,*,artifact_projects,test_projects):
    """Pure ordering policy. Claims revalidate under the journal transaction."""
    if (not enabled(m) or m["status"]!="active" or not m["created_at"]<=now<m["expires_at"]
            or m.get("goal_evaluation") or m["used_decisions"]>=m["max_decisions"]):
        return None,"grant_or_budget_not_live"
    if m.get("remote_evidence") or m.get("remote_goal"):
        return None,"remote_evidence_separate_route"
    if not source_candidate(m,policy,m["owner_user_id"]):
        return None,"stopping_checkpoint_not_ready"
    project=m["project"]
    if project not in artifact_projects:
        return None,"artifact_project_not_enabled"
    # All three lanes are one-shot; a terminal failed or ambiguous claim is
    # a blocker, not a reason to replay it.
    if not source_bundle(m):
        if m.get("source_evidence"):
            return None,"source_attempt_not_observed"
        return "source","eligible"
    if not test_provenance(m):
        if m.get("test_evidence"):
            return None,"test_attempt_not_passed"
        if project not in test_projects:
            return None,"local_unittest_project_not_enabled"
        if not test_candidate(m,policy,m["owner_user_id"]):
            return None,"test_checkpoint_not_ready"
        return "test","eligible"
    if not scope_bundle(m):
        if m.get("scope_evidence"):
            return None,"scope_attempt_not_observed"
        if not scope_candidate(m,policy,m["owner_user_id"],now):
            return None,"scope_checkpoint_not_ready"
        return "scope","eligible"
    return None,"ready"


def auto_claim_allowed(m,policy,owner,message,now,lane,projects):
    if (not enabled(m) or owner!=m["owner_user_id"] or message!=m["message_id"]
            or owner not in policy.owners or m["generation"]!=policy.generation
            or m["chat_id"]!=policy.chat_id or not policy.execution_enabled
            or policy.projects.get(m["project"])!=m["repository"]):
        return False
    # The caller supplies the already configured per-lane project set.
    # A claim cannot skip another lane or use the original message for manual I/O.
    expected,_=next_lane(m,policy,now,artifact_projects=projects,test_projects=projects)
    return expected==lane


def status(m,policy,now,*,artifact_projects,test_projects):
    if not enabled(m):
        return "Autonomous Evidence · not_opted_in"
    lane,reason=next_lane(m,policy,now,artifact_projects=artifact_projects,test_projects=test_projects)
    state=readiness(m)
    if state=="ready" and not m.get("goal_evaluation"):
        from mission_goal_evaluation import build_contract
        if not contract_within_limit(build_contract(m)):
            reason="goal_contract_over_limit"
    return "\n".join(["Autonomous Evidence · "+state,
        "Mission: "+m["mission_id"]+" · "+m["status"],
        "Source: "+((m.get("source_evidence") or [{}])[-1].get("state","not_observed")),
        "Tests: "+(test_provenance(m) or (m.get("test_evidence") or [{}])[-1].get("state","not_observed")),
        "Scope: "+(m.get("scope_evidence") or {}).get("state","not_observed"),
        "Next: "+(lane or reason),
        "One-shot original grant only; no automatic post-expiry execution or replay."])


def contract_within_limit(c):
    return len(json.dumps(c,ensure_ascii=False,separators=(",",":")).encode("utf-8"))<=MAX_CONTRACT_BYTES
