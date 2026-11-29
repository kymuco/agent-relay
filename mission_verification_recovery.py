"""One verification-only recovery of the latest native autonomous task.

Original terminal event and lineage are immutable. A successful recovery is
a distinct Host observation, not another Developer turn or a fabricated event.
This version deliberately supports the existing admitted local test route only.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from artifact_registry import merge_mission_required, parse_artifact_requests
from mission_autonomous import AUTONOMOUS_GRANT, _verified_history, native_admissions_valid
from mission_continuation import digest
from work_feedback import result_record
from verification_routing import verification_record, admit_plan


def candidate(mission, grant, *, legacy_paths=None):
    if (not mission or mission["status"]!="active"
            or grant.get("autonomous_grant")!=AUTONOMOUS_GRANT
            or not grant.get("base_required") or not grant.get("execution_grant")
            or grant.get("scope")!="isolated_branches_only"
            or grant.get("merge_allowed") is not False or grant.get("peer_delegation_allowed") is not False
            or grant.get("integration_branch")!="agentrelay/"+grant["agent_id"]+"/mission-"+grant["mission_id"]
            or mission.get("renewal") or mission.get("continuation_preview")
            or any(mission["used_"+k]>mission["max_"+k] for k in ("tasks","worker_turns","decisions"))):
        return None
    ledger=mission["task_ledger"]
    integration=mission.get("integration") or {}
    proofs=integration.get("lineage") or []
    if len(ledger)<3 or len(proofs)!=len(ledger):
        return None
    last,prior=ledger[-1],ledger[-2]
    if not isinstance(prior.get("result"),dict) or not isinstance(prior.get("review"),dict):
        return None
    raw=last.get("result") or {}
    proof=last.get("lineage") or {}
    n=last["task_no"]
    if (n!=len(ledger) or last["source"]!="native"
            or last["state"] not in ("returned","interrupted")
            or last["work_status"] not in ("failed","interrupted")
            or last.get("review") is not None or last.get("recovery")
            or raw.get("work_status")!=last["work_status"]
            or raw.get("mission_id")!=grant["mission_id"] or raw.get("work_id")!=last["work_id"]
            or raw.get("project")!=grant["project"] or raw.get("repository")!=grant["repository"]
            or raw.get("branch")!=grant["integration_branch"] or last["branch"]!=grant["integration_branch"]
            or raw.get("proposal_sha256")!=last["proposal_sha256"]
            or raw.get("event_id")!=last["event_id"]
            or not re.fullmatch(r"[0-9a-f]{32}",last.get("event_id") or "")
            or last["worker_attempts"]!=[{"turn_no":n,"state":"report_returned"}]
            or not last["task_charged"] or last["depends_on_task_no"]!=n-1
            or integration.get("state")!="unverified"
            or integration.get("head_sha")!=prior["result"]["commit_sha"]
            or integration.get("event_id")!=prior["event_id"] or integration.get("work_id")!=prior["work_id"]
            or proof.get("parent_sha")!=last["base_sha"] or last["base_sha"]!=integration["head_sha"]
            or proofs[-1]!={**proof,"work_id":last["work_id"]}
            or not all(re.fullmatch(r"[0-9a-f]{40}",proof.get(k) or "") for k in ("commit_sha","tree_sha"))
            or proof["commit_sha"]==last["base_sha"] or proof["tree_sha"]==proofs[-2]["tree_sha"]
            or mission["used_tasks"]!=n or mission["used_worker_turns"]!=n
            or not native_admissions_valid(mission,ledger)):
        return None
    prefix={**mission,"task_ledger":ledger[:-1],"used_tasks":n-1,"used_worker_turns":n-1,
            "integration":{**integration,"lineage":proofs[:-1],"lineage_state":"verified",
                           "state":"observed_head" if prior["work_status"]=="completed" else "needs_review"}}
    if _verified_history(prefix) is None or not native_admissions_valid(prefix,ledger[:-1]):
        return None
    if (prior["review"]["decision"]!=last["decision"] or last["decision"]["action"]!="propose_task"
            or proof["commit_sha"] in {p["commit_sha"] for p in proofs[:-1]}):
        return None
    prev=prior["result"].get("result") or {}
    plan=verification_record(prev.get("verification"),last["base_sha"])
    if not plan or plan["admission"]!="admitted" or plan["route"]!="local":
        return None
    inherited=[{k:a[k] for k in ("source","path","required","delivery")}
               for a in prev.get("artifacts",[]) if a.get("source")=="github_repository" and a.get("required") is True]
    item=next((p for p in mission.get("post_commits",[])
               if p["checkpoint"]["task_no"]==n),None)
    if item:
        if legacy_paths is not None:
            return None
        cp=item["checkpoint"]
        if (cp["grant_sha256"]!=digest(grant) or cp["mission_id"]!=grant["mission_id"]
                or cp["work_id"]!=last["work_id"] or cp["branch"]!=last["branch"]
                or cp["proposal_sha256"]!=last["proposal_sha256"]
                or cp["commit_sha"]!=proof["commit_sha"] or cp["tree_sha"]!=proof["tree_sha"]
                or cp["parent_sha"]!=proof["parent_sha"] or cp["generation"]!=grant["generation"]
                or cp["predecessor_event_id"]!=prior["event_id"]
                or cp["predecessor_result_sha256"]!=digest(prior["result"])):
            return None
        report=cp["developer_report"]
        proposed=report["verification"] or {}
        if proposed.get("route")!="local" or proposed.get("preset")!=plan["preset"]:
            return None
        fresh=report["artifacts"]
        summary=report["summary"]
        if any(a["source"]!="github_repository" for a in fresh):
            return None
        source="durable_checkpoint"
    else:
        if legacy_paths is None:
            return None
        fresh=[dict(source="github_repository",path=p,required=True,delivery="link") for p in legacy_paths]
        # Explicit owner declaration, not reconstructed worker output.
        proposed=dict(route="local",preset=plan["preset"],reason="Owner-authorized verification recovery")
        source="legacy_owner"
        summary=""
    try:
        artifacts=merge_mission_required(inherited,parse_artifact_requests(fresh))
    except (ValueError,TypeError):
        return None
    return dict(schema_version=1,mission_id=grant["mission_id"],generation=grant["generation"],
        grant_sha256=digest(grant),task_no=n,work_id=last["work_id"],repository=grant["repository"],
        project=grant["project"],branch=last["branch"],proposal_sha256=last["proposal_sha256"],
        parent_sha=proof["parent_sha"],commit_sha=proof["commit_sha"],tree_sha=proof["tree_sha"],
        original_event_id=last["event_id"],original_result_sha256=digest(raw),
        history_sha256=digest([{**t,"review":None} if t is last else t for t in ledger]),
        source=source,checkpoint_sha256=item["checkpoint_sha256"] if item else None,
        legacy_paths=legacy_paths,plan=proposed,artifacts=artifacts,developer_summary=summary)


def normalize_observation(cp, raw):
    """Reuse exact-SHA validators without inventing a legacy Developer report."""
    if not isinstance(raw,dict):
        return None
    status="ready" if cp["source"]=="durable_checkpoint" else "report_unavailable"
    if (raw.get("developer_status")!=status or raw.get("repository")!=cp["repository"]
            or raw.get("branch")!=cp["branch"] or raw.get("commit_sha")!=cp["commit_sha"]
            or raw.get("remote_verified") is not True):
        return None
    clean=result_record({**raw,"developer_status":"ready"},0)
    clean["developer_status"]=status
    clean["developer_summary"]=cp["developer_summary"][:2200]
    return clean


def normalize_evidence(cp, raw):
    """Require genuine exact-SHA local test evidence, all required locators."""
    clean=normalize_observation(cp,raw)
    if clean is None:
        return None
    sha=cp["commit_sha"]
    if (clean.get("commit_sha")!=sha or clean.get("remote_verified") is not True
            or clean.get("repository")!=cp["repository"] or clean.get("branch")!=cp["branch"]):
        return None
    plan=clean.get("verification") or {}
    execution=clean.get("execution") or {}
    workspace=clean.get("workspace") or {}
    expected=admit_plan(cp["plan"],sha,{"local_presets":[cp["plan"]["preset"]]})
    if (plan!=expected or workspace.get("status")!="prepared"
            or execution.get("status")!="passed" or execution.get("preset")!=plan["preset"]
            or execution.get("exit_code")!=0):
        return None
    actual=[{k:a[k] for k in ("source","path","required","delivery")}
            for a in clean.get("artifacts",[]) if a.get("source")=="github_repository"]
    if (actual!=cp["artifacts"] or any(a["required"] and a["status"]!="available"
                                      for a in clean.get("artifacts",[]))):
        return None
    return clean


def effective_result(cp, original, proof, clean, recovery_id):
    return {**original,"work_status":"completed","commit_sha":cp["commit_sha"],
            "remote_verified":True,"lineage_status":"verified","lineage":proof,
            "observed_at":datetime.now(timezone.utc).isoformat(),
            "evidence_level":"verification_recovery","goal_evaluated":False,"pending_count":0,
            "result":clean,"recovery":{"recovery_id":recovery_id,"source":cp["source"],
                "original_terminal":original,"request_sha256":digest(cp),
                "developer_report_missing":cp["source"]=="legacy_owner"}}
