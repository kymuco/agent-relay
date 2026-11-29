"""Explicit post-expiry verification authority; never development authority.

V1 admits exactly one existing local unittest evidence rerun. Future lanes
need separate explicit authorizations; this grant does not authorize them.
"""
from __future__ import annotations
import json
from mission_continuation import digest

SECONDS=3600
CAPABILITIES={"local_unittest_runs":1,"source_reads":0,"scope_reads":0,
    "goal_turns":0,"completion":False,"developer_turns":0,"repository_writes":False,
    "merge":False,"reactivate":False}


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mission_post_verification (
        mission_id TEXT PRIMARY KEY,chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,
        body TEXT NOT NULL,sha256 TEXT NOT NULL,UNIQUE(chat_id,message_id))""")


def read_grant(db,mid):
    row=db.execute("SELECT chat_id,message_id,body,sha256 FROM mission_post_verification WHERE mission_id=?",(mid,)).fetchone()
    if not row:
        return None
    g=json.loads(row[2])
    original=db.execute("SELECT grant_body FROM missions WHERE mission_id=?",(mid,)).fetchone()
    if (digest(g)!=row[3] or g["mission_id"]!=mid or g["chat_id"]!=row[0]
            or g["message_id"]!=row[1] or g["capabilities"]!=CAPABILITIES
            or g["deadline"]!=g["authorized_at"]+SECONDS or not original
            or g["original_grant_sha256"]!=digest(json.loads(original[0]))):
        raise ValueError("post verification grant identity mismatch")
    return {**g,"grant_sha256":row[3]}


def expired_checkpoint(m,policy,owner,now):
    """Structural checks only, after explicit expired-state and policy checks.

    This copy never enters a scheduler, dispatcher, Developer or goal gate.
    """
    from mission_test_evidence import candidate
    if (not m or m.get("status")!="expired" or m.get("end_reason")!="deadline_reached"
            or type(m.get("ended_at")) is not int or not m["expires_at"]<=m["ended_at"]<=now
            or m.get("renewal") or m.get("completion")
            or m.get("owner_user_id")!=owner or owner not in policy.owners
            or m.get("generation")!=policy.generation or m.get("chat_id")!=policy.chat_id
            or policy.projects.get(m.get("project"))!=m.get("repository") or not policy.execution_enabled):
        return None
    return candidate({**m,"status":"active"},policy,owner)


def make_grant(m,cp,raw_grant,*,owner,chat,message,now):
    return dict(schema_version=1,mission_id=m["mission_id"],owner_user_id=owner,
        chat_id=chat,message_id=message,generation=m["generation"],project=m["project"],
        repository=cp["repository"],branch=cp["branch"],commit_sha=cp["commit_sha"],
        original_expires_at=m["expires_at"],original_ended_at=m["ended_at"],
        original_grant_sha256=digest(json.loads(raw_grant)),checkpoint_sha256=digest(cp),
        authorized_at=now,deadline=now+SECONDS,capabilities=dict(CAPABILITIES))


def insert_grant(db,g):
    checksum=digest(g)
    db.execute("INSERT INTO mission_post_verification VALUES (?,?,?,?,?)",
        (g["mission_id"],g["chat_id"],g["message_id"],json.dumps(g,ensure_ascii=False,sort_keys=True),checksum))
    return {**g,"grant_sha256":checksum}


def bound_checkpoint(m,cp):
    """Historical identity, independent of current expiry (not admission)."""
    g=(m or {}).get("post_verification")
    if not g or not cp:
        return None
    if (g.get("capabilities")!=CAPABILITIES
            or g.get("grant_sha256")!=digest({k:v for k,v in g.items() if k!="grant_sha256"})
            or g.get("checkpoint_sha256")!=digest(cp)
            or any(g.get(k)!=cp.get(k) for k in ("mission_id","generation","repository","branch","commit_sha","project"))
            or g.get("owner_user_id")!=m.get("owner_user_id") or g.get("chat_id")!=m.get("chat_id")
            or g.get("original_expires_at")!=m.get("expires_at")):
        return None
    return {**cp,"post_verification_sha256":g["grant_sha256"]}


def live_checkpoint(m,policy,owner,now):
    g=(m or {}).get("post_verification") or {}
    if (not g or not g["authorized_at"]<=now<g["deadline"]
            or g["original_ended_at"]!=m.get("ended_at")
            or g["generation"]!=policy.generation):
        return None
    return bound_checkpoint(m,expired_checkpoint(m,policy,owner,now))


def status(m,policy,now):
    if not m or not m.get("post_verification"):
        return "Post-Mission Verification · not_authorized"
    g=m["post_verification"]
    rows=m.get("test_evidence",[])
    r=rows[-1] if rows else None
    state=("live" if live_checkpoint(m,policy,m["owner_user_id"],now) else "not_live")
    from datetime import datetime,timezone
    return "\n".join(["Post-Mission Verification · "+state,
        "Mission: "+m["mission_id"]+" · "+m["status"],
        "Commit: "+g["commit_sha"],"Grant: "+g["grant_sha256"],
        "Deadline UTC: "+datetime.fromtimestamp(g["deadline"],timezone.utc).isoformat(),
        "Unittest attempts: "+str(int(bool(r)))+"/1 · "+(r["state"] if r else "not_claimed"),
        "Only local unittest evidence. Developer, writes, reactivation, goal turns and completion not authorized."])
