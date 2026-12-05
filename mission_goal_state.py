"""Durable one-shot owner-authorized goal assessment. No completion authority."""
from __future__ import annotations

import json
from mission_continuation import digest
from mission_autonomous import AUTONOMOUS_GRANT, _verified_history, native_admissions_valid
from mission_goal_evaluation import build_contract, parse_evaluation

MAX_GOAL_ATTEMPTS=2
AUTO_GOAL_RETRY={"schema_version":1,"max_attempts":2,"mode":"format_only"}
FORMAT_RETRY_CODES=frozenset(('format_length','format_json','format_fields','criterion_coverage',
    'criterion_fields','criterion_identity','criterion_status','criterion_reason','evidence_identity',
    'observed_evidence_required','contract_mismatch'))


def initialize_goal(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mission_goal_evaluations (
        mission_id TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
        owner_user_id INTEGER NOT NULL, request_body TEXT NOT NULL, request_sha256 TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('ready','claimed','observed','failed','interrupted','discarded')),
        claimed_at INTEGER, ended_at INTEGER, reason TEXT, evaluation_body TEXT, evaluation_sha256 TEXT,
        UNIQUE(chat_id,message_id))""")


def initialize_goal_history(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mission_goal_history (
        mission_id TEXT NOT NULL, attempt_no INTEGER NOT NULL,
        chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,
        body TEXT NOT NULL,sha256 TEXT NOT NULL,
        PRIMARY KEY(mission_id,attempt_no),UNIQUE(chat_id,message_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS mission_goal_retry_sources (
        mission_id TEXT PRIMARY KEY, mode TEXT NOT NULL,
        source_body TEXT NOT NULL,source_sha256 TEXT NOT NULL)""")


def read_goal_history(db,mid):
    rows=db.execute("""SELECT attempt_no,body,sha256 FROM mission_goal_history
        WHERE mission_id=? ORDER BY attempt_no""",(mid,)).fetchall()
    out=[]
    for no,body,checksum in rows:
        r=json.loads(body)
        if digest(r)!=checksum or no!=len(out)+1 or r["attempt_no"]!=no:
            raise ValueError("goal history digest mismatch")
        out.append(r)
    return out


def read_retry_source(db,mid):
    row=db.execute("SELECT mode,source_body,source_sha256 FROM mission_goal_retry_sources WHERE mission_id=?",(mid,)).fetchone()
    if row is None:
        return None
    body=json.loads(row[1])
    if digest(body)!=row[2] or body.get("mode")!=row[0]:
        raise ValueError("goal retry source digest mismatch")
    return body


def retry_reason(mission,policy,*,automatic=False):
    """Pure policy: retries need new evidence or an actual failed attempt."""
    m=mission or {}
    a=m.get("goal_evaluation") or {}
    history=m.get("goal_evaluation_history",[])
    if not a or len(history)+1>=MAX_GOAL_ATTEMPTS:
        return None
    if a.get("state") not in ("failed","interrupted","discarded","observed"):
        return None
    if (m.get("completion_attempt") or {}).get("state")=="claimed":
        return None
    cp=goal_candidate(m,policy)
    if not cp:
        return None
    old=a.get("request") or {}
    if any(old.get(k)!=cp[k] for k in ("mission_id","generation","repository","branch",
                                      "head_sha","intent_sha256","event_id")):
        return None
    changed=old.get("contract_sha256")!=cp["contract_sha256"]
    if automatic:
        # Never automatically resend after ambiguous transport or restart.
        # Only a returned but invalid structured assessment may be repaired.
        if (m.get("goal_retry_policy")!=AUTO_GOAL_RETRY or m.get("format_recovery") is not True or a["state"]!="failed"
                or a.get("reason") not in FORMAT_RETRY_CODES or changed):
            return None
        return "format_recovery"
    if changed:
        return "contract_changed"
    if a["state"] in ("failed","interrupted"):
        return "failed_attempt" if a["state"]=="failed" else "interrupted_attempt"
    return None


def archive_and_rearm(db,m,cp,*,mode,reason,chat_id,message_id,now):
    mid=m["mission_id"]
    old=m["goal_evaluation"]
    row=db.execute("SELECT chat_id,message_id,owner_user_id FROM mission_goal_evaluations WHERE mission_id=?",(mid,)).fetchone()
    no=len(m.get("goal_evaluation_history",[]))+1
    source=dict(mode=mode,reason=reason,authorized_at=now,chat_id=chat_id,message_id=message_id,
        previous_request_sha256=digest(old["request"]),new_request_sha256=digest(cp),attempt_no=no+1)
    archive=dict(attempt_no=no,chat_id=row[0],message_id=row[1],owner_user_id=row[2],**old)
    db.execute("INSERT INTO mission_goal_history VALUES (?,?,?,?,?,?)",
        (mid,no,row[0],row[1],json.dumps(archive,ensure_ascii=False,sort_keys=True),digest(archive)))
    db.execute("""UPDATE mission_goal_evaluations SET chat_id=?,message_id=?,request_body=?,
        request_sha256=?,state='ready',claimed_at=NULL,ended_at=NULL,reason=NULL,
        evaluation_body=NULL,evaluation_sha256=NULL WHERE mission_id=?""",
        (chat_id,message_id,json.dumps(cp,ensure_ascii=False,sort_keys=True),digest(cp),mid))
    db.execute("INSERT INTO mission_goal_retry_sources VALUES (?,?,?,?)",
        (mid,mode,json.dumps(source,ensure_ascii=False,sort_keys=True),digest(source)))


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
            or mission.get("remote_evidence") or mission.get("remote_goal")
            or any(r["state"]=="claimed" for r in mission.get("source_evidence",[])+mission.get("test_evidence",[]))
            or (mission.get("scope_evidence") or {}).get("state")=="claimed"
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
    from mission_auto_evidence import readiness,contract_within_limit
    if "evidence_policy" in mission and readiness(mission)!="ready":
        return None
    c=build_contract(mission)
    if "evidence_policy" in mission and not contract_within_limit(c):
        return None
    return dict(schema_version=1,mission_id=mission["mission_id"],generation=mission["generation"],
        repository=mission["repository"],branch=c["branch"],head_sha=c["head_sha"],
        manifest_sha256=c["manifest_sha256"],contract_sha256=c["contract_sha256"],
        intent_sha256=c["intent_sha256"],event_id=ledger[-1]["event_id"],
        used_decisions_before=mission["used_decisions"]-int(claimed),max_decisions=mission["max_decisions"])



def recovery_status(mission,policy):
    if not mission:
        return "Миссий пока нет."
    m=mission
    a=m.get("goal_evaluation")
    history=m.get("goal_evaluation_history",[])
    lines=["Goal Recovery · read-only", "Mission: "+m["mission_id"]+" · "+m["status"],
        f"Attempts: {len(history)+int(a is not None)}/{MAX_GOAL_ATTEMPTS}",
        f"Decisions: {m['used_decisions']}/{m['max_decisions']}"]
    for no,attempt in enumerate(history+([a] if a else []),1):
        lines.append(f"Attempt {no} · {attempt['state']} · "+(attempt.get("reason") or "no_failure"))
        lines.append("  Contract: "+attempt["request"]["contract_sha256"])
        if attempt.get("evaluation"):
            lines.append("  Evaluation: "+attempt["evaluation"]["evaluation_sha256"])
    if m.get("goal_retry_source"):
        src=m["goal_retry_source"]
        lines.append("Retry source: "+src["mode"]+" · "+src["reason"])
    authority=(a or {}).get("request",{}).get("post_goal_authority")
    if authority:
        from datetime import datetime,timezone
        lines.extend(["Post-goal authority: one assessment only",
            "Deadline UTC: "+datetime.fromtimestamp(authority["deadline"],timezone.utc).isoformat(),
            "Development and completion: not authorized"])
        recommendation=("await_attempt" if a["state"]=="claimed" else
            "post_goal_assessed_completion_requires_separate_admission" if a["state"]=="observed" and
            a["evaluation"]["all_satisfied"] else "post_goal_attempt_terminal_owner_review")
    elif m["status"]!="active":
        recommendation="terminal_or_inactive"
    elif not a:
        recommendation="await_initial_evaluation"
    elif a["state"] in ("ready","claimed"):
        recommendation="await_attempt"
    elif retry_reason(m,policy,automatic=True):
        recommendation="automatic_format_recovery"
    elif retry_reason(m,policy):
        recommendation="explicit_retry_allowed"
    elif m["used_decisions"]>=m["max_decisions"]:
        recommendation="decision_budget_exhausted"
    elif len(history)+1>=MAX_GOAL_ATTEMPTS:
        recommendation="attempt_limit_reached"
    elif a.get("evaluation"):
        c=build_contract(m)
        if c["contract_sha256"]!=a["request"]["contract_sha256"]:
            recommendation="stale_assessment_blocked"
        elif a["evaluation"]["all_satisfied"]:
            recommendation="completion_admission"
        else:
            recommendation="new_evidence_or_owner_review_required"
            for item in a["evaluation"]["criteria"]:
                if item["status"]!="satisfied":
                    lines.append(item["criterion_id"]+" · "+item["status"]+" · "+item["reason"][:180])
    else:
        recommendation="blocked_or_owner_review_required"
    lines.append("Next: "+recommendation)
    lines.append("Нет автоматического повторения неоднозначного вызова, открытия исполнительного цикла или полномочия на запись.")
    return "\n".join(lines)
