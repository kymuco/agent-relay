"""One explicit exact-SHA test-only observation, separate from terminal work."""
from __future__ import annotations
import json
from mission_continuation import digest
from mission_source_evidence import candidate as source_candidate, checkpoint as source_checkpoint, current_bundle as current_source_bundle
from mission_verification import verification_history
from local_workspace import workspace_record
from local_execution import execution_record

REASONS=frozenset(("remote_mismatch","verification_denied","workspace_unavailable","test_details_unavailable",
    "workspace_changed","grant_or_checkpoint_changed","unexpected_error"))


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mission_test_evidence (
        mission_id TEXT NOT NULL,task_no INTEGER NOT NULL,chat_id INTEGER NOT NULL,
        message_id INTEGER NOT NULL,owner_user_id INTEGER NOT NULL,
        request_body TEXT NOT NULL,request_sha256 TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('claimed','observed','unavailable','discarded','interrupted')),
        claimed_at INTEGER NOT NULL,ended_at INTEGER,reason TEXT,
        observation_body TEXT,observation_sha256 TEXT,
        PRIMARY KEY(mission_id,task_no),UNIQUE(chat_id,message_id))""")


def _checkpoint(m):
    if not m:
        return None,"mission_missing"
    cp=source_checkpoint(m)
    if not cp:
        return None,"source_checkpoint_unavailable"
    source=current_source_bundle(m)
    if not source:
        return None,"source_bundle_unavailable_or_stale"
    history=verification_history(m)
    if not history or not history[-1]["observations"]:
        return None,"verification_history_unavailable"
    o=history[-1]["observations"][-1]
    plan=o["plan"] or {}
    if o["commit_sha"]!=cp["commit_sha"]:
        return None,"verification_sha_mismatch"
    if (plan.get("admission")!="admitted" or plan.get("route") not in ("local","hybrid")
            or plan.get("preset")!="unittest"):
        return None,"original_unittest_plan_not_admitted"
    if (o["local"] or {}).get("preset")!="unittest":
        return None,"original_unittest_execution_unavailable"
    return dict(schema_version=1,mission_id=cp["mission_id"],generation=cp["generation"],
        project=m["project"],repository=cp["repository"],branch=cp["branch"],task_no=cp["task_no"],
        work_id=cp["work_id"],event_id=cp["event_id"],commit_sha=cp["commit_sha"],
        commit_tree=cp["commit_tree"],parent_sha=cp["parent_sha"],manifest_sha256=cp["manifest_sha256"],
        source_bundle_sha256=source["observation_sha256"],preset="unittest",
        original_execution_sha256=digest(o["local"])),"checkpoint_ready"


def checkpoint(m):
    return _checkpoint(m)[0]


def candidate(m,policy,owner):
    if not source_candidate(m,policy,owner):
        return None
    if any(r["state"]=="claimed" for r in m.get("source_evidence",[])):
        return None
    return checkpoint(m)


def normalize(cp,o):
    if not isinstance(o,dict) or set(o)!={"request_sha256","workspace","execution","remote_head_before","remote_head_after"}:
        return None
    sha=cp["commit_sha"]
    if (o["request_sha256"]!=digest(cp) or o["remote_head_before"]!=sha or o["remote_head_after"]!=sha):
        return None
    w=workspace_record(o["workspace"],sha)
    e=execution_record(o["execution"],w,sha)
    if not w or not e or e.get("preset")!="unittest" or not e.get("test_details"):
        return None
    return dict(request_sha256=digest(cp),workspace=w,execution=e,remote_head_before=sha,remote_head_after=sha)


def read_rows(db,mid):
    out=[]
    for no,chat,msg,owner,body,checksum,state,claimed,ended,reason,observation,od in db.execute(
        """SELECT task_no,chat_id,message_id,owner_user_id,request_body,request_sha256,state,
           claimed_at,ended_at,reason,observation_body,observation_sha256
           FROM mission_test_evidence WHERE mission_id=? ORDER BY task_no""",(mid,)):
        cp=json.loads(body)
        o=json.loads(observation) if observation else None
        if (digest(cp)!=checksum or cp["mission_id"]!=mid or cp["task_no"]!=no
                or (state=="observed")!=(o is not None)
                or (o is not None and (digest(o)!=od or normalize(cp,o)!=o))):
            raise ValueError("test evidence digest mismatch")
        out.append(dict(request=cp,state=state,chat_id=chat,message_id=msg,owner_user_id=owner,
            claimed_at=claimed,ended_at=ended,reason=reason,observation=o,observation_sha256=od))
    return out


def bound_request(m,request):
    cp=checkpoint(m)
    if "post_verification_sha256" in request:
        from mission_post_verification import bound_checkpoint
        return bound_checkpoint(m,cp)
    return cp


def claim_live(m,cp,policy,now):
    if (not m or m["mission_id"]!=cp["mission_id"]
            or not any(r["request"]==cp and r["state"]=="claimed" for r in m.get("test_evidence",[]))):
        return False
    if "post_verification_sha256" in cp:
        from mission_post_verification import live_checkpoint
        return live_checkpoint(m,policy,m["owner_user_id"],now)==cp
    return m["status"]=="active" and now<m["expires_at"] and candidate(m,policy,m["owner_user_id"])==cp


def current_bundle(m):
    rows=m.get("test_evidence",[]) if m else []
    if not rows:
        return None
    r=rows[-1]
    if (r["state"]!="observed" or r["request"]!=bound_request(m,r["request"])
            or r["owner_user_id"]!=m.get("owner_user_id") or r["chat_id"]!=m.get("chat_id")
            or normalize(r["request"],r["observation"])!=r["observation"]
            or digest(r["observation"])!=r["observation_sha256"]):
        return None
    return r


def status(m,page=1):
    if not m:
        return "Миссий пока нет."
    rows=m.get("test_evidence",[])
    r=rows[-1] if rows else None
    e=(r.get("observation") or {}).get("execution") if r else None
    provenance=("automatic_rerun" if r and m.get("evidence_policy") and r["message_id"]==m["message_id"] else "explicit_rerun")
    if not r:
        history=verification_history(m)
        e=history[-1]["observations"][-1]["local"] if history else None
        provenance="native_execution"
        if not e or not e.get("test_details"):
            _,reason=_checkpoint(m)
            return "Test Evidence · not_observed\nCheckpoint: "+reason
    lines=["Test Evidence · "+(r["state"] if r else "observed")+" · "+provenance]
    if r:
        lines.append("Checkpoint: "+("matches" if r["request"]==bound_request(m,r["request"]) else "stale"))
        if r["reason"]:
            lines.append("Reason: "+r["reason"])
    if e and e.get("test_details"):
        d=e["test_details"]
        lines.extend(["Commit: "+e["commit_sha"],"Workspace: "+e["workspace_id"],
            f"Local: {e['status']} · tests: {e['tests_run']} · exit: {e['exit_code']}",
            " · ".join(k+": "+str(v) for k,v in d["counts"].items()),
            "Details digest: "+d["details_sha256"]])
        if r:
            lines.append("Bundle digest: "+r["observation_sha256"])
        pages=max(1,(len(d["tests"])+9)//10)
        page=min(max(1,page),pages)
        lines.append(f"Tests: page {page}/{pages}")
        for item in d["tests"][(page-1)*10:page*10]:
            lines.append(item["outcome"]+" · "+item["test_id"])
    lines.append("Наблюдения unittest callbacks; не независимый sandbox, не доказательство покрытия или семантики.")
    return "\n".join(lines)
