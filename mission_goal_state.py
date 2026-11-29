"""Durable one-shot owner-authorized goal assessment. No completion authority."""
from __future__ import annotations

import json
from mission_continuation import digest
from mission_autonomous import AUTONOMOUS_GRANT, _verified_history, native_admissions_valid
from mission_goal_evaluation import build_contract, parse_evaluation


def initialize_goal(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mission_goal_evaluations (
        mission_id TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
        owner_user_id INTEGER NOT NULL, request_body TEXT NOT NULL, request_sha256 TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('ready','claimed','observed','failed','interrupted','discarded')),
        claimed_at INTEGER, ended_at INTEGER, reason TEXT, evaluation_body TEXT, evaluation_sha256 TEXT,
        UNIQUE(chat_id,message_id))""")


def read_goal(db,mid):
    row=db.execute("""SELECT request_body,request_sha256,state,claimed_at,ended_at,reason,
        evaluation_body,evaluation_sha256 FROM mission_goal_evaluations WHERE mission_id=?""",(mid,)).fetchone()
    if not row:
        return None
    body,checksum,state,claimed,ended,reason,result,checksum_result=row
    request=json.loads(body)
    evaluation=json.loads(result) if result else None
    if digest(request)!=checksum or (evaluation is not None and digest(evaluation)!=checksum_result):
        raise ValueError("goal evaluation evidence digest mismatch")
    return dict(request=request,state=state,claimed_at=claimed,ended_at=ended,reason=reason,evaluation=evaluation)


def goal_candidate(mission,policy,*,claimed=False):
    if (not mission or mission["status"]!="active" or not policy.execution_enabled
            or mission.get("autonomous_grant")!=AUTONOMOUS_GRANT
            or mission.get("generation")!=policy.generation
            or mission.get("owner_user_id") not in policy.owners
            or mission.get("chat_id")!=policy.chat_id
            or policy.projects.get(mission.get("project"))!=mission.get("repository")
            or mission.get("execution_grant") is not True
            or mission.get("base_required") is not True
            or mission.get("scope")!="isolated_branches_only"
            or mission.get("merge_allowed") is not False or mission.get("peer_delegation_allowed") is not False
            or mission.get("renewal") or mission.get("continuation_preview")
            or mission["used_decisions"]>mission["max_decisions"]
            or (not claimed and mission["used_decisions"]>=mission["max_decisions"])):
        return None
    ledger=_verified_history(mission)
    if (not ledger or not native_admissions_valid(mission,ledger)
            or ledger[-1]["review"]["decision"]["action"]!="propose_finish"
            or any(r["state"] in ("ready","claimed") for r in mission.get("recoveries",[])+mission.get("verification_recoveries",[]))):
        return None
    # Wait for the existing observational lanes to settle before spending a turn.
    terminal=("observed","unavailable","interrupted","discarded")
    regressions=mission.get("regression_evidence",[])
    snapshots=mission.get("project_snapshots",[])
    if ({r["request"]["task_no"] for r in regressions if r["state"] in terminal}
            != {t["task_no"] for t in ledger}
            or not snapshots or snapshots[-1]["request"]["task_no"]!=ledger[-1]["task_no"]
            or snapshots[-1]["state"] not in terminal):
        return None
    c=build_contract(mission)
    return dict(schema_version=1,mission_id=mission["mission_id"],generation=mission["generation"],
        repository=mission["repository"],branch=c["branch"],head_sha=c["head_sha"],
        manifest_sha256=c["manifest_sha256"],contract_sha256=c["contract_sha256"],
        intent_sha256=c["intent_sha256"],event_id=ledger[-1]["event_id"],
        used_decisions_before=mission["used_decisions"]-int(claimed),max_decisions=mission["max_decisions"])
