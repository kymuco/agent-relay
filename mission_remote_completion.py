"""SEC-02f5e1: local remote-evidence completion admission.

Separate from the legacy local-test completion policy. This module has no
network I/O or write authority. Only the existing completion journal may
admit an automatic finish after a fresh identity-checked remote observation.
"""
import json

from mission_continuation import digest
from mission_manifest import build_manifest
from mission_finish import AUTO_COMPLETION, record_body
from mission_remote_goal import candidate_for_request, parse
from mission_remote_goal_state import read as read_goal
from mission_remote_acquisition import read as read_acquisition


def preview(db,m,policy,*,owner,mode,idle,now,projects):
    try:
        if (not m or mode!="automatic" or idle is not True or not projects
                or m["status"]!="active" or owner!=m["owner_user_id"]
                or m.get("completion_policy")!=AUTO_COMPLETION
                or m.get("goal_evaluation") or m.get("completion")
                or m.get("agency_origin") or m.get("renewal")
                or not m["created_at"]<=now<m["expires_at"]):
            return None
        row=read_goal(db,m["mission_id"])
        if not row or row["state"]!="observed":
            return None
        req=row["request"]
        evaluation=row["evaluation"]
        if (m["used_decisions"]!=req["used_decisions_before"]+1
                or m["used_decisions"]>m["max_decisions"]
                or (m.get("remote_goal") or {}).get("request_sha256")!=digest(req)
                or (m.get("remote_goal") or {}).get("evaluation_sha256")!=row["evaluation_sha256"]
                or not m["created_at"]<=row["claimed_at"]<=row["ended_at"]<=now
                or row["ended_at"]>=m["expires_at"]):
            return None
        basis={k:v for k,v in m.items() if k not in ("remote_goal","completion_attempt")}
        basis["used_decisions"]-=1
        eligible=candidate_for_request(db,basis,policy,projects,now,req)
        if eligible is None or eligible[0]!=req:
            return None
        c=eligible[1]
        payload={k:evaluation[k] for k in ("schema_version","manifest_sha256","contract_sha256","criteria")}
        normalized=parse(json.dumps(payload,ensure_ascii=False),c)
        if normalized!=evaluation or not normalized["all_satisfied"]:
            return None
        manifest=build_manifest(m)
        if (not manifest or manifest["manifest_sha256"]!=c["manifest_sha256"]
                or manifest["consistency"]!="consistent" or manifest["coverage"]!="observed"
                or manifest["conflicts"] or manifest["gaps"]):
            return None
        acquisition=read_acquisition(db,m["mission_id"])
        if not acquisition or acquisition["state"]!="observed":
            return None
        acp=acquisition["request"]
        rb=c["remote_basis"]
        source=acp["source_request"]
        if (acp["checkpoint_sha256"]!=rb["checkpoint_sha256"]
                or acquisition["observation_sha256"]!=rb["observation_sha256"]
                or source["commit_sha"]!=c["head_sha"]
                or source["parent_sha"]!=rb["parent_sha"]
                or source["commit_tree"]!=rb["tree_sha"]
                or acp["repository_id"]!=rb["repository_id"]):
            return None
        from collaboration_dynamic_evidence import remote_scope_descriptor
        descriptor=remote_scope_descriptor(acp["changed_paths"],source["parent_sha"],
            m["integration"]["base_tree"],source["commit_tree"],source["commit_sha"],
            source["snapshot_sha256"],acp["allowed_paths"])
        if descriptor is None:
            return None
        identity=dict(mission_id=m["mission_id"],generation=m["generation"],
            repository=c["repository"],branch=c["branch"],head_sha=c["head_sha"],
            manifest_sha256=c["manifest_sha256"],contract_sha256=c["contract_sha256"],
            intent_sha256=c["intent_sha256"],evaluation_sha256=evaluation["evaluation_sha256"],
            grant_sha256=digest(m["autonomous_grant"]),request_sha256=digest(req),
            expires_at=m["expires_at"],used_decisions=m["used_decisions"],
            used_tasks=m["used_tasks"],used_worker_turns=m["used_worker_turns"],
            remote_goal=dict(repository_id=rb["repository_id"],base_sha=rb["parent_sha"],
                base_tree=m["integration"]["base_tree"],head_tree=rb["tree_sha"],
                checkpoint_sha256=rb["checkpoint_sha256"],observation_sha256=rb["observation_sha256"],
                remote_basis_sha256=digest(rb),assessment_sha256=row["evaluation_sha256"],
                scope_descriptor=descriptor))
        if rb.get("evidence_version")==2:
            identity["remote_goal"]["base_ref"]=rb["base_ref"]
        return dict(local_ready=True,identity=identity,evaluation=evaluation,
                    checks=dict(owner="pass",live_grant="pass",executor_idle="pass",
                        remote_evidence_identity="pass",evaluation_identity="pass",
                        evaluation_schema_and_digest="pass",all_criteria_satisfied="pass",
                        manifest_consistency="pass",manifest_coverage="pass",
                        formal_finish_authority="blocked"))
    except (ValueError,TypeError,KeyError,AttributeError,IndexError,RecursionError):
        return None


def record(m,req,p,*,head,observed_at,now):
    """Same completion record schema; no source bytes or fabricated test data."""
    r=record_body({**m,"goal_evaluation":{"evaluation":p["evaluation"]}},req,p,
                  head=head,observed_at=observed_at,now=now)
    r["remote_goal_basis"]=req["identity"]["remote_goal"]
    r["completion_kind"]="host_admitted_remote_model_assessment"
    return r
