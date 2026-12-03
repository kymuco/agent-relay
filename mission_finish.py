"""NA-07.7.4: durable completion, separate from development authority."""
from __future__ import annotations

import json

from mission_completion import local_preview
from mission_continuation import digest
from mission_manifest import build_manifest

AUTO_COMPLETION={"schema_version":1,"mode":"automatic","goal_evaluation":True,"formal_finish":True}
MANUAL_SECONDS=120
REMOTE_MAX_AGE=15


def initialize_completion(db):
    # Older SQLite CHECK constraints cannot be altered in place. Preserve all
    # row IDs, grant bytes, lifecycle fields and the single-active invariant.
    sql=db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='missions'").fetchone()[0]
    if "'completed'" not in sql:
        db.execute("SAVEPOINT mission_completion_schema")
        try:
            db.execute("""CREATE TABLE missions_completion_v2 (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, mission_id TEXT NOT NULL UNIQUE,
                chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, grant_body TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('active','revoked','expired','invalidated','completed')),
                ended_at INTEGER,end_reason TEXT,UNIQUE(chat_id,message_id))""")
            old_seq=db.execute("SELECT seq FROM sqlite_sequence WHERE name='missions'").fetchone()
            db.execute("INSERT INTO missions_completion_v2 SELECT * FROM missions")
            db.execute("DROP TABLE missions")
            db.execute("ALTER TABLE missions_completion_v2 RENAME TO missions")
            if old_seq:
                db.execute("UPDATE sqlite_sequence SET seq=max(seq,?) WHERE name='missions'",(old_seq[0],))
            db.execute("CREATE UNIQUE INDEX one_active_mission ON missions(status) WHERE status='active'")
        except BaseException:
            db.execute("ROLLBACK TO mission_completion_schema")
            db.execute("RELEASE mission_completion_schema")
            raise
        db.execute("RELEASE mission_completion_schema")
    db.execute("""CREATE TABLE IF NOT EXISTS mission_completion_attempts (
        attempt_id TEXT PRIMARY KEY, mission_id TEXT NOT NULL, chat_id INTEGER NOT NULL,
        message_id INTEGER NOT NULL, mode TEXT NOT NULL CHECK(mode IN ('manual','automatic')),
        request_body TEXT NOT NULL, request_sha256 TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('claimed','completed','blocked','interrupted')),
        ended_at INTEGER,reason TEXT,UNIQUE(chat_id,message_id))""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_claimed_completion
        ON mission_completion_attempts(mission_id) WHERE state='claimed'""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_automatic_completion
        ON mission_completion_attempts(mission_id) WHERE mode='automatic'""")
    db.execute("""CREATE TABLE IF NOT EXISTS mission_completion_records (
        mission_id TEXT PRIMARY KEY, record_body TEXT NOT NULL, record_sha256 TEXT NOT NULL)""")


def read_completion(db,mid):
    r=db.execute("SELECT record_body,record_sha256 FROM mission_completion_records WHERE mission_id=?",(mid,)).fetchone()
    if not r:
        return None
    body=json.loads(r[0])
    if digest(body)!=r[1]:
        raise ValueError("completion record digest mismatch")
    return {**body,"completion_sha256":r[1]}


def read_completion_attempt(db,mid):
    r=db.execute("""SELECT request_body,request_sha256,state,ended_at,reason FROM mission_completion_attempts
        WHERE mission_id=? ORDER BY rowid DESC LIMIT 1""",(mid,)).fetchone()
    if not r:
        return None
    req=json.loads(r[0])
    if digest(req)!=r[1]:
        raise ValueError("completion request digest mismatch")
    return dict(request=req,state=r[2],ended_at=r[3],reason=r[4])


def finish_candidate(mission,policy,*,owner,mode,idle,now):
    m=mission or {}
    if mode not in ("manual","automatic"):
        return None
    if mode=="automatic" and (m.get("completion_policy")!=AUTO_COMPLETION or m.get("status")!="active"):
        return None
    p=local_preview(m,policy,owner_user_id=owner,idle=idle,now=now,completion_only=mode=="manual")
    if not p["local_ready"]:
        return None
    return p


def record_body(m,req,preview,*,head,observed_at,now):
    record=dict(schema_version=1,mission_id=m["mission_id"],repository=m["repository"],
        project=m["project"],branch=req["identity"]["branch"],head_sha=head,
        original_goal=m["goal"],original_criteria=m["criteria"],original_expires_at=m["expires_at"],
        previous_status=m["status"],previous_ended_at=m.get("ended_at"),previous_end_reason=m.get("end_reason"),
        completed_at=now,authority=dict(mode=req["mode"],owner_user_id=req["owner_user_id"],
            chat_id=req["chat_id"],message_id=req["message_id"],authorized_at=req["authorized_at"],
            deadline=req["deadline"],attempt_id=req["attempt_id"],generation=req["identity"]["generation"],
            grant_sha256=req["identity"]["grant_sha256"],original_grant_sha256=req["grant_body_sha256"],
            request_sha256=digest(req),completion_policy=m.get("completion_policy")),
        manifest=build_manifest(m),evaluation=m["goal_evaluation"]["evaluation"],
        admission=dict(identity=req["identity"],checks={**preview["checks"],"formal_finish_authority":"pass",
            "remote_head":"pass","checkpoint_recheck":"pass"},observed_head=head,observed_at=observed_at),
        budget={k:m[k] for k in ("used_decisions","max_decisions","used_tasks","max_tasks",
                                 "used_worker_turns","max_worker_turns")},
        completion_kind="host_admitted_model_assessment",
        semantic_certification=False,execution_authorized=False,merge_authorized=False)
    if m.get("semantic_repair"):
        record["semantic_repair"]=m["semantic_repair"]
    if "post_goal" in req["identity"]:
        record["post_goal_assessment"]=dict(identity=req["identity"]["post_goal"],
            authority=m["goal_evaluation"]["request"]["post_goal_authority"],
            retry_source=m["goal_retry_source"],previous_attempt=m["goal_evaluation_history"][0])
    return record


def completion_report(mission):
    if not mission:
        return "Миссий пока нет."
    r=mission.get("completion")
    if not r:
        a=mission.get("completion_attempt")
        return ("Mission Completion · "+a["state"]+" · "+(a["reason"] or "pending")
                if a else "Mission Completion · not_completed")
    b=r["budget"]
    lines=["Mission Completion · completed", "Mission: "+r["mission_id"],
           "Previous state: "+r["previous_status"],"Authority: "+r["authority"]["mode"],
           "HEAD: "+r["head_sha"],"Manifest: "+r["manifest"]["manifest_sha256"],
           "Evaluation: "+r["evaluation"]["evaluation_sha256"],
           "Criteria: "+str(r["evaluation"]["counts"]["satisfied"])+"/"+str(len(r["original_criteria"])),
           f"Decisions: {b['used_decisions']}/{b['max_decisions']} · tasks: {b['used_tasks']}/{b['max_tasks']} · worker turns: {b['used_worker_turns']}/{b['max_worker_turns']}"]
    from datetime import datetime, timezone
    if r.get("post_goal_assessment"):
        lines.append("Assessment authority: post_expiry_goal_only · attempt 2/2")
        lines.append("Previous evaluation: "+r["post_goal_assessment"]["identity"]["previous_evaluation_sha256"])
        lines.append("Evidence bundles: source / tests / scope bound")
    lines.append("Completed at: "+datetime.fromtimestamp(r["completed_at"],timezone.utc).isoformat())
    lines.append("Goal: "+r["original_goal"][:300])
    for criterion,item in zip(r["original_criteria"],r["evaluation"]["criteria"]):
        lines.append(item["criterion_id"]+" · "+item["status"]+" · "+criterion[:180])
    lines.append("Completion digest: "+r["completion_sha256"])
    lines.append("Host допустил завершение по оценке модели и наблюдениям. Не независимая сертификация семантики, не merge и не новое право исполнения.")
    return "\n".join(lines)
