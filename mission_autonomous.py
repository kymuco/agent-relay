"""NA-07.6.3.4.3: immutable opt-in authority and deterministic preview.

No scheduler, write ticket, remote operation, task reservation or execution.
The caller must refresh live Host policy; the next stage must additionally
revalidate and independently check the remote head immediately before dispatch.
"""
from __future__ import annotations

import json
import re

from mission_admission import evaluate_admission
from mission_cognition import parse_decision
from mission_continuation import digest
from mission_ledger import ledger_counts

AUTONOMOUS_GRANT = {
    "schema_version": 1,
    "mode": "bounded_sequential",
    "executor": "github",
    "delegation": "direct",
    "continuation": True,
    "review": True,
    "max_attempts_per_task": 1,
    "merge": False,
    "peer_delegation": False,
    "formal_finish": False,
}


def _sha(value, length=40):
    return isinstance(value,str) and re.fullmatch(r"[0-9a-f]{%d}" % length,value) is not None


def _verified_history(mission, *, require_latest_review=True):
    """Exact returned sequence; optionally exclude the pending latest review."""
    ledger=mission.get("task_ledger") or []
    integration=mission.get("integration") or {}
    proofs=integration.get("lineage") or []
    branch=mission.get("integration_branch")
    counts=ledger_counts(ledger)
    if (not ledger or len(ledger)!=len(proofs) or counts["tasks"]!=len(ledger)
            or counts["tasks"]!=mission["used_tasks"]
            or counts["worker_turns"]!=mission["used_worker_turns"]
            or integration.get("repository")!=mission["repository"]
            or integration.get("branch")!=branch
            or integration.get("lineage_state")!="verified"
            or integration.get("state") not in ("observed_head","needs_review")):
        return None
    parent=integration.get("initial_base_sha")
    tree=integration.get("base_tree")
    if not _sha(parent) or not _sha(tree):
        return None
    work_ids,events,commits,proposals=set(),set(),{parent},set()
    for no,(t,proof) in enumerate(zip(ledger,proofs),1):
        r=t.get("result") or {}
        review=t.get("review") or {}
        sha=r.get("commit_sha")
        event=r.get("event_id")
        wid=r.get("work_id")
        proposal=t.get("proposal_sha256")
        attempts=t.get("worker_attempts")
        if (t.get("task_no")!=no or t.get("task_id")!=f'{mission["mission_id"]}:{no}'
                or t.get("mission_id")!=mission["mission_id"]
                or t.get("depends_on_task_no")!=(no-1 if no>1 else None)
                or t.get("branch")!=branch or t.get("base_sha")!=parent
                or t.get("state")!="returned" or not t.get("task_charged")
                or attempts!=[{"turn_no":no,"state":"report_returned"}]
                or t.get("work_status")!=r.get("work_status")
                or r.get("work_status") not in ("completed","needs_review")
                or r.get("mission_id")!=mission["mission_id"]
                or r.get("project")!=mission["project"] or r.get("repository")!=mission["repository"]
                or r.get("branch")!=branch or r.get("proposal_sha256")!=proposal
                or not _sha(proposal,64) or proposal in proposals
                or type(wid) is not int or wid<=0 or wid in work_ids or t.get("work_id")!=wid
                or not _sha(event,32) or event in events or t.get("event_id")!=event
                or r.get("remote_verified") is not True or r.get("lineage_status")!="verified"
                or not _sha(sha) or sha in commits
                or proof.get("parent_sha")!=parent or proof.get("commit_sha")!=sha
                or proof.get("work_id")!=wid or not _sha(proof.get("tree_sha"))
                or proof["tree_sha"]==tree
                or t.get("lineage")!={k:proof[k] for k in ("parent_sha","commit_sha","tree_sha","verified_at")}
                or r.get("lineage")!={k:proof[k] for k in ("parent_sha","commit_sha","tree_sha","verified_at")}
                or ((no<len(ledger) or require_latest_review)
                    and (review.get("state")!="observed" or review.get("event_id")!=event))):
            return None
        try:
            decision=parse_decision(json.dumps(t.get("decision"),ensure_ascii=False))
            parsed_review=(parse_decision(json.dumps(review.get("decision"),ensure_ascii=False))
                           if no<len(ledger) or require_latest_review else None)
        except (TypeError,ValueError):
            return None
        if decision["action"]!="propose_task" or decision["task"]!=t.get("task"):
            return None
        # An observed stopping decision cannot be silently bypassed.
        if no>1 and previous_review!=decision:
            return None
        if no<len(ledger) and parsed_review["action"]!="propose_task":
            from mission_semantic_repair import transition
            if not transition(mission,t,ledger[no]):
                return None
            previous_review=ledger[no]["decision"]
        else:
            previous_review=parsed_review
        parent,tree=sha,proof["tree_sha"]
        work_ids.add(wid);events.add(event);commits.add(sha);proposals.add(proposal)
    if (integration.get("head_sha")!=parent or integration.get("event_id")!=event
            or integration.get("work_id")!=wid):
        return None
    return ledger


def native_admissions_valid(mission, ledger):
    """Verify immutable reservations against their exact historical ledger prefix."""
    if len(ledger)<3:
        return True
    first_candidate=ledger[1].get("admission") or {}
    if first_candidate!=mission.get("autonomous_dispatch"):
        return False
    initial_budget=first_candidate.get("budget") or {}
    if type(initial_budget.get("used_decisions")) is not int:
        return False
    from mission_review_recovery import extra_debits
    from mission_semantic_repair import archived_debits, transition
    repair=mission.get("semantic_repair") or {}
    debits=archived_debits(mission)
    repair_no=repair.get("task_no",0)
    for index in range(1,len(ledger)):
        t,previous=ledger[index],ledger[index-1]
        c=t.get("admission") or {}
        if bool(c.get("semantic_repair")) != (repair_no==index+1) or (c.get("semantic_repair") and not transition(mission,previous,t)):
            return False
        if (t.get("authority")!="autonomous_grant" or c.get("schema_version")!=1
                or c.get("outcome")!="eligible_preview"
                or c.get("reason")!="requires_fresh_remote_and_dispatch_admission"
                or c.get("execution_enabled") is not False or c.get("remote_checked") is not False
                or c.get("task_no")!=index+1 or c.get("mission_id")!=mission["mission_id"]
                or c.get("generation")!=mission["generation"] or c.get("expires_at")!=mission["expires_at"]
                or c.get("repository")!=mission["repository"] or c.get("branch")!=t["branch"]
                or c.get("base_sha")!=t["base_sha"] or c.get("previous_event_id")!=previous["event_id"]
                or c.get("previous_work_id")!=previous["work_id"] or c.get("decision")!=t["decision"]
                or c.get("grant_sha256")!=digest(mission["autonomous_grant"])
                or c.get("history_sha256")!=digest(ledger[:index])
                or c.get("proposal_sha256")!=t["proposal_sha256"]):
            return False
        identity={k:v for k,v in c.items() if k not in (
            "schema_version","outcome","reason","execution_enabled","remote_checked","proposal_sha256")}
        if digest(identity)!=c["proposal_sha256"]:
            return False
        budget=c.get("budget") or {}
        if (any(budget.get(k)!=mission[k] for k in ("max_tasks","max_worker_turns","max_decisions"))
                or budget.get("used_tasks")!=index or budget.get("used_worker_turns")!=index
                or budget.get("used_decisions")!=initial_budget["used_decisions"]+index-1+extra_debits(ledger[:index])
                    +(debits if 2<repair_no<=index+1 else 0)):
            return False
    return mission["used_decisions"]-mission.get("goal_evaluation_used_decisions",0)-debits==initial_budget["used_decisions"]-(debits if repair_no==2 else 0)+len(ledger)-2+extra_debits(ledger)+int(
        (ledger[-1].get("review") or {}).get("claimed_at") is not None)


def evaluate_autonomous(mission, policy, facts, *, now: int):
    """Only a historical readiness decision. No current remote-head claim."""
    def outcome(state,reason,**extra):
        return dict(schema_version=1,outcome=state,reason=reason,
                    execution_enabled=False,remote_checked=False,**extra)
    if not mission or mission.get("autonomous_grant")!=AUTONOMOUS_GRANT:
        return outcome("deny","autonomous_grant_absent")
    if (mission.get("status")!="active" or not policy.execution_enabled
            or mission.get("execution_grant") is not True
            or mission.get("admission_preview") is not True
            or mission.get("base_required") is not True
            or mission.get("scope")!="isolated_branches_only"
            or mission.get("merge_allowed") is not False
            or mission.get("peer_delegation_allowed") is not False
            or mission.get("generation")!=policy.generation
            or mission.get("owner_user_id") not in policy.owners
            or mission.get("chat_id")!=policy.chat_id
            or policy.projects.get(mission.get("project"))!=mission.get("repository")
            or not mission["created_at"]<=now<mission["expires_at"]
            or mission.get("renewal")):
        return outcome("deny","grant_not_live")
    if mission.get("integration_branch")!="agentrelay/"+mission["agent_id"]+"/mission-"+mission["mission_id"]:
        return outcome("deny","branch_scope_changed")
    if not mission.get("task_ledger"):
        return outcome("wait","initial_task_not_returned")
    ledger=_verified_history(mission)
    if ledger is None or not native_admissions_valid(mission,ledger):
        return outcome("wait","checkpoint_not_ready_or_unverified")
    last=ledger[-1]
    decision=last["review"]["decision"]
    repair=None
    if decision["action"]!="propose_task":
        from mission_semantic_repair import proposal
        repair=proposal(mission,policy,now) if decision["action"]=="propose_finish" else None
        if repair is None:
            return outcome("stop",decision["action"],task_no=last["task_no"],
                           base_sha=last["result"]["commit_sha"])
        decision=repair["decision"]
    if (mission["used_decisions"]>=mission["max_decisions"]
            or mission["used_tasks"]>=mission["max_tasks"]
            or mission["used_worker_turns"]>=mission["max_worker_turns"]):
        return outcome("stop","budget_exhausted")
    if any(" ".join(t["task"].split()).casefold()==" ".join(decision["task"].split()).casefold()
           for t in ledger):
        return outcome("deny","identical_previous_task")
    base=evaluate_admission(mission,decision,facts)
    if base is None:
        return outcome("wait","executor_busy")
    if base["outcome"]!="eligible_preview":
        return outcome("deny",base["reason"])
    identity=dict(mission_id=mission["mission_id"],generation=mission["generation"],
        expires_at=mission["expires_at"],repository=mission["repository"],
        branch=mission["integration_branch"],task_no=last["task_no"]+1,
        base_sha=last["result"]["commit_sha"],previous_event_id=last["event_id"],
        previous_work_id=last["work_id"],decision=decision,
        grant_sha256=digest(mission["autonomous_grant"]),history_sha256=digest(ledger),
        budget={k:mission[k] for k in ("used_tasks","used_worker_turns","used_decisions",
                                      "max_tasks","max_worker_turns","max_decisions")})
    if repair:
        identity["semantic_repair"]=repair
    return outcome("eligible_preview","requires_fresh_remote_and_dispatch_admission",
                   **identity,proposal_sha256=digest(identity))
