"""One explicitly authorized assessment of an expired stopping checkpoint.

No scheduler reactivation, repository writes, tests or completion authority.
The existing goal attempt limit and original decision budget remain ceilings.
"""
from __future__ import annotations
import json
from mission_continuation import digest
from mission_goal_state import goal_candidate, MAX_GOAL_ATTEMPTS
from mission_source_evidence import current_bundle as source_bundle
from mission_test_evidence import current_bundle as test_bundle
from mission_scope_evidence import current_bundle as scope_bundle

SECONDS=3600
MAX_PROMPT_BYTES=240000
IDENTITY=("mission_id","generation","repository","branch","head_sha","intent_sha256","event_id")
CAPABILITIES=dict(goal_turns=1,developer_turns=0,local_execution=False,
    repository_writes=False,reactivate=False,completion=False,external_reads=False)


def checkpoint(m,policy,owner,now,*,claimed=False,completion_check=False):
    if (not m or m["status"]!="expired" or m.get("end_reason")!="deadline_reached"
            or type(m.get("ended_at")) is not int or not m["expires_at"]<=m["ended_at"]<=now
            or m.get("owner_user_id")!=owner or owner not in policy.owners
            or m.get("renewal") or m.get("completion")
            or (not completion_check and (m.get("completion_attempt") or {}).get("state")=="claimed")):
        return None,"expired_stopping_mission_required"
    cp=goal_candidate({**m,"status":"active"},policy,claimed=claimed)
    if not cp:
        return None,"checkpoint_or_budget_not_ready"
    s,t,q=source_bundle(m),test_bundle(m),scope_bundle(m)
    if not (s and t and q):
        return None,"source_test_scope_evidence_required"
    bundles=dict(source=s["observation_sha256"],tests=t["observation_sha256"],scope=q["observation_sha256"])
    return (cp,bundles),""


def make_request(m,policy,raw,*,owner,message,now):
    a=(m or {}).get("goal_evaluation") or {}
    if (not a or a.get("state")!="observed" or not a.get("evaluation")
            or len(m.get("goal_evaluation_history",[]))+1>=MAX_GOAL_ATTEMPTS
            or a.get("claimed_at") is None or a.get("ended_at") is None
            or not m["created_at"]<=a["claimed_at"]<=a["ended_at"]<m["expires_at"]):
        return None,"prior_observed_attempt_required"
    found,reason=checkpoint(m,policy,owner,now)
    if not found:
        return None,reason
    cp,bundles=found
    old=a["request"]
    if any(old.get(k)!=cp[k] for k in IDENTITY) or old.get("contract_sha256")==cp["contract_sha256"]:
        return None,"new_contract_for_same_checkpoint_required"
    from mission_goal_evaluation import goal_prompt
    if len(goal_prompt({**m,"goal_retry_source":{"mode":"post_expiry"}}).encode("utf-8"))>MAX_PROMPT_BYTES:
        return None,"goal_prompt_over_limit"
    auth=dict(schema_version=1,mode="post_expiry_goal_only",owner_user_id=owner,
        chat_id=m["chat_id"],message_id=message,authorized_at=now,deadline=now+SECONDS,
        original_expires_at=m["expires_at"],original_ended_at=m["ended_at"],
        original_grant_sha256=digest(json.loads(raw)),previous_request_sha256=digest(old),
        previous_evaluation_sha256=a["evaluation"]["evaluation_sha256"],
        evidence_bundles=bundles,capabilities=dict(CAPABILITIES))
    return {**cp,"post_goal_authority":auth},""


def valid_record(m,raw):
    """Structural durable binding, not a live authorization check."""
    a=m["goal_evaluation"]
    req=a["request"]
    g=req.get("post_goal_authority")
    if not g:
        return True
    history=m.get("goal_evaluation_history",[])
    src=m.get("goal_retry_source") or {}
    if len(history)!=1:
        return False
    old=history[0]
    prior=old.get("evaluation") or {}
    return bool(g["schema_version"]==1 and g["mode"]=="post_expiry_goal_only"
        and g["capabilities"]==CAPABILITIES and g["owner_user_id"]==m["owner_user_id"]
        and g["chat_id"]==m["chat_id"] and g["deadline"]==g["authorized_at"]+SECONDS
        and g["original_expires_at"]==m["expires_at"]
        and g["original_grant_sha256"]==digest(json.loads(raw))
        and g["previous_request_sha256"]==digest(old["request"])
        and g["previous_evaluation_sha256"]==prior.get("evaluation_sha256")
        and src.get("mode")=="post_expiry" and src.get("reason")=="contract_changed"
        and src.get("authorized_at")==g["authorized_at"] and src.get("message_id")==g["message_id"]
        and src.get("chat_id")==g["chat_id"]
        and a.get("claimed_at")==g["authorized_at"]
        and all(old["request"].get(k)==req.get(k) for k in IDENTITY)
        and old["request"]["contract_sha256"]!=req["contract_sha256"])


def live(m,req,policy,now):
    g=req.get("post_goal_authority")
    if not g or not g["authorized_at"]<=now<g["deadline"]:
        return False
    a=(m or {}).get("goal_evaluation") or {}
    if (a.get("state")!="claimed" or a.get("request")!=req
            or g["original_ended_at"]!=m.get("ended_at")):
        return False
    found,_=checkpoint(m,policy,g["owner_user_id"],now,claimed=True)
    if not found:
        return False
    cp,bundles=found
    return req=={**cp,"post_goal_authority":g} and bundles==g["evidence_bundles"]


def evaluation_claim_live(m,req,policy,now):
    if "post_goal_authority" in req:
        return live(m,req,policy,now)
    return bool(m and m["status"]=="active" and now<m["expires_at"]
                and goal_candidate(m,policy,claimed=True)==req)


def completed_assessment(m,policy,owner,now):
    """Historical post-goal authority is consumed, not extended by completion.

    The caller must separately admit a fresh owner-only completion request.
    The original deadline and the post-goal deadline need not still be live.
    """
    a=(m or {}).get("goal_evaluation") or {}
    req=a.get("request") or {}
    g=req.get("post_goal_authority")
    if (not g or a.get("state")!="observed" or not a.get("evaluation")
            or g.get("capabilities")!=CAPABILITIES
            or g.get("mode")!="post_expiry_goal_only" or g.get("schema_version")!=1
            or g.get("owner_user_id")!=owner or g.get("chat_id")!=m.get("chat_id")
            or g.get("original_expires_at")!=m.get("expires_at")
            or g.get("original_ended_at")!=m.get("ended_at")
            or g.get("deadline")!=g.get("authorized_at",0)+SECONDS
            or not m["expires_at"]<=m["ended_at"]<=g["authorized_at"]
            or a.get("claimed_at")!=g["authorized_at"]
            or type(a.get("ended_at")) is not int
            or not a["claimed_at"]<=a["ended_at"]<g["deadline"]
            or a["ended_at"]>now):
        return None
    history=m.get("goal_evaluation_history",[])
    if len(history)!=1 or m.get("goal_evaluation_used_decisions")!=2:
        return None
    old=history[0]
    src=m.get("goal_retry_source") or {}
    if (old.get("state")!="observed" or not old.get("evaluation")
            or type(old.get("claimed_at")) is not int or type(old.get("ended_at")) is not int
            or not m["created_at"]<=old["claimed_at"]<=old["ended_at"]<m["expires_at"]
            or g.get("previous_request_sha256")!=digest(old["request"])
            or g.get("previous_evaluation_sha256")!=old["evaluation"]["evaluation_sha256"]
            or src.get("mode")!="post_expiry" or src.get("reason")!="contract_changed"
            or src.get("authorized_at")!=g["authorized_at"] or src.get("message_id")!=g["message_id"]
            or src.get("chat_id")!=g["chat_id"] or src.get("attempt_no")!=2
            or src.get("previous_request_sha256")!=digest(old["request"])
            or src.get("new_request_sha256")!=digest(req)
            or any(old["request"].get(k)!=req.get(k) for k in IDENTITY)
            or old["request"]["contract_sha256"]==req["contract_sha256"]):
        return None
    found,_=checkpoint(m,policy,owner,now,claimed=True,completion_check=True)
    if not found:
        return None
    cp,bundles=found
    if req!={**cp,"post_goal_authority":g} or bundles!=g.get("evidence_bundles"):
        return None
    return dict(authority_sha256=digest(g),evidence_bundles=bundles,
        previous_evaluation_sha256=g["previous_evaluation_sha256"],
        assessment_ended_at=a["ended_at"])
