"""NA-07.8.2.1: bounded immutable source bytes, never semantic certification."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import math
from pathlib import PurePosixPath
from urllib.error import HTTPError, URLError
from http.client import IncompleteRead
from urllib.request import Request, build_opener

from artifact_registry import _path, _valid_repo, _tree_entries
from feedback_loop import read_commit_identity
from github_ci import _NoRedirect
from mission_continuation import digest
from mission_regression import sha
from mission_snapshot import candidate as snapshot_candidate

MAX_FILES=8
MAX_FILE_BYTES=48000
MAX_TOTAL_BYTES=100000
MAX_HTTP_BYTES=80000
MAX_STORED_BYTES=240000
TEXT_SUFFIXES=frozenset((".py",".md",".rst",".txt",".js",".ts",".tsx",".jsx",
    ".java",".kt",".go",".rs",".c",".h",".cpp",".hpp",".cs",".html",".css"))
REASONS=frozenset(("identity_unavailable","identity_mismatch","tree_unavailable",
    "tree_mismatch","blob_unavailable","blob_invalid","unsupported_text","size_limit",
    "unexpected_error","grant_or_checkpoint_changed","blob_rate_limited","blob_network",
    "blob_server_error","blob_http_denied","blob_http_unavailable","blob_response_invalid"))
RECOVERABLE=frozenset(("blob_unavailable","blob_rate_limited","blob_network","blob_server_error"))
MAX_READ_ATTEMPTS=3
MAX_BACKOFF=60


class BlobReadError(Exception):
    def __init__(self,reason):
        self.reason=reason
        super().__init__(reason)


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mission_source_evidence (
        mission_id TEXT NOT NULL,task_no INTEGER NOT NULL CHECK(task_no BETWEEN 1 AND 30),
        chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,owner_user_id INTEGER NOT NULL,
        request_body TEXT NOT NULL,request_sha256 TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('claimed','observed','unavailable','discarded','interrupted')),
        claimed_at INTEGER NOT NULL,ended_at INTEGER,reason TEXT,observation_body TEXT,observation_sha256 TEXT,
        PRIMARY KEY(mission_id,task_no),UNIQUE(chat_id,message_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS mission_source_recovery (
        mission_id TEXT PRIMARY KEY,chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,
        prior_body TEXT NOT NULL,prior_sha256 TEXT NOT NULL,authority_body TEXT NOT NULL,
        authority_sha256 TEXT NOT NULL,UNIQUE(chat_id,message_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS mission_source_reads (
        mission_id TEXT NOT NULL,claim_message_id INTEGER NOT NULL,blob_sha TEXT NOT NULL,
        attempt INTEGER NOT NULL CHECK(attempt BETWEEN 1 AND 3),started_at INTEGER NOT NULL,
        outcome TEXT,http_status INTEGER,next_at INTEGER,
        PRIMARY KEY(mission_id,claim_message_id,blob_sha,attempt))""")


def read_recovery(db,mid):
    r=db.execute("""SELECT chat_id,message_id,prior_body,prior_sha256,authority_body,authority_sha256
        FROM mission_source_recovery WHERE mission_id=?""",(mid,)).fetchone()
    if not r:
        return None
    chat,msg,body,checksum,auth,ad=r
    old,g=json.loads(body),json.loads(auth)
    if (digest(old)!=checksum or digest(g)!=ad or g["mission_id"]!=mid
            or g["chat_id"]!=chat or g["message_id"]!=msg
            or g["prior_sha256"]!=checksum or g["request_sha256"]!=digest(old["request"])
            or old["state"]!="unavailable" or old["reason"] not in RECOVERABLE):
        raise ValueError("source recovery identity mismatch")
    return dict(prior=old,authority=g,authority_sha256=ad)


def read_attempts(db,mid):
    return [dict(claim_message_id=msg,blob_sha=blob,attempt=n,started_at=start,
                 outcome=outcome,http_status=code,next_at=next_at)
            for msg,blob,n,start,outcome,code,next_at in db.execute(
                """SELECT claim_message_id,blob_sha,attempt,started_at,outcome,http_status,next_at
                   FROM mission_source_reads WHERE mission_id=? ORDER BY claim_message_id,blob_sha,attempt""",(mid,))]


def text_path(path):
    if not _path(path):
        return False
    p=PurePosixPath(path)
    return (p.suffix.lower() in TEXT_SUFFIXES and all(not part.startswith(".") for part in p.parts)
        and not any(word in p.name.casefold() for word in ("credential","secret","password","auth_data","private_key","token")))


def checkpoint(m):
    """Structural identity only. Works on historical ledger without granting I/O."""
    from mission_manifest import build_manifest
    if not m:
        return None
    cp=snapshot_candidate({**m,"status":"active"})
    rows=m.get("project_snapshots",[])
    if not cp or not rows:
        return None
    row=rows[-1]
    o=row.get("observation") or {}
    if (row["state"]!="observed" or row["request"]!=cp
            or digest(o)!=row.get("observation_sha256")
            or o.get("head_state")!="matched_at_both_reads"
            or o.get("head_before")!=cp["commit_sha"] or o.get("head_after")!=cp["commit_sha"]):
        return None
    manifest=build_manifest(m)
    if manifest["consistency"]!="consistent":
        return None
    required=cp["required_artifacts"]
    observed=o.get("required_artifacts",[])
    if not 1<=len(required)<=MAX_FILES or len(required)!=len(observed):
        return None
    paths=[]
    for req,item in zip(required,observed):
        path=req["path"]
        blob=req["recorded_blob"]
        if (not text_path(path) or not sha(blob) or item!=dict(path=path,state="matches",
                git_blob_sha=blob,recorded_blob=blob)):
            return None
        paths.append(dict(path=path,git_blob_sha=blob))
    if len({x["path"] for x in paths})!=len(paths):
        return None
    return dict(schema_version=1,mission_id=cp["mission_id"],generation=cp["generation"],
        repository=cp["repository"],branch=cp["branch"],task_no=cp["task_no"],
        work_id=cp["work_id"],event_id=cp["event_id"],commit_sha=cp["commit_sha"],
        commit_tree=cp["commit_tree"],parent_sha=cp["parent_sha"],
        snapshot_sha256=row["observation_sha256"],manifest_sha256=manifest["manifest_sha256"],
        intent_sha256=manifest["intent_sha256"],paths=paths)


def candidate(m,policy,owner):
    from mission_autonomous import AUTONOMOUS_GRANT,_verified_history,native_admissions_valid
    if (not m or m["status"]!="active" or not policy.execution_enabled
            or m.get("owner_user_id")!=owner or owner not in policy.owners
            or m.get("generation")!=policy.generation or m.get("chat_id")!=policy.chat_id
            or policy.projects.get(m.get("project"))!=m.get("repository")
            or m.get("autonomous_grant")!=AUTONOMOUS_GRANT
            or m.get("execution_grant") is not True or m.get("renewal") or m.get("continuation_preview")
            or m.get("scope")!="isolated_branches_only" or m.get("merge_allowed") is not False
            or m.get("peer_delegation_allowed") is not False
            or (m.get("goal_evaluation") or {}).get("state") in ("ready","claimed")
            or (m.get("completion_attempt") or {}).get("state")=="claimed"
            or any(r["state"] in ("ready","claimed") for r in m.get("recoveries",[])+m.get("verification_recoveries",[]))):
        return None
    ledger=_verified_history(m)
    if (not ledger or not native_admissions_valid(m,ledger)
            or ledger[-1]["review"]["decision"]["action"]!="propose_finish"):
        return None
    return checkpoint(m)


def git_blob(raw):
    return hashlib.sha1(b"blob "+str(len(raw)).encode("ascii")+b"\0"+raw).hexdigest()


def text_record(path,blob,raw):
    if not text_path(path) or not sha(blob) or not isinstance(raw,bytes) or len(raw)>MAX_FILE_BYTES:
        raise ValueError("size_limit")
    if git_blob(raw)!=blob:
        raise ValueError("blob_invalid")
    try:
        text=raw.decode("utf-8")
    except UnicodeError as exc:
        raise ValueError("unsupported_text") from exc
    if any(ord(c)<32 and c not in "\t\n\r" or ord(c)==127 for c in text):
        raise ValueError("unsupported_text")
    return dict(path=path,git_blob_sha=blob,size=len(raw),
                content_sha256=hashlib.sha256(raw).hexdigest(),encoding="utf-8",content=text)


def _number(headers,key):
    try:
        v=float(headers.get(key,""))
        return v if math.isfinite(v) and v>=0 else None
    except (TypeError,ValueError):
        return None


def _http_failure(exc):
    code=exc.code
    headers=exc.headers or {}
    retry=_number(headers,"Retry-After")
    reset=_number(headers,"X-RateLimit-Reset")
    if code==429 or (code==403 and (headers.get("X-RateLimit-Remaining")=="0" or retry is not None)):
        delay=retry if retry is not None else max(1,reset-time.time()+1) if reset is not None else 60
        return "blob_rate_limited",max(1,math.ceil(delay))
    if code in (500,502,503,504):
        return "blob_server_error",None
    return ("blob_http_denied" if code in (401,403,404) else "blob_http_unavailable"),None


def _wait(seconds,permitted):
    until=time.monotonic()+seconds
    while permitted():
        left=until-time.monotonic()
        if left<=0:
            return True
        time.sleep(min(left,0.5))
    return False


def read_blob(repo,blob,*,permitted,audit=None):
    if not _valid_repo(repo) or not sha(blob) or not permitted():
        raise BlobReadError("grant_or_checkpoint_changed")
    headers={"Accept":"application/vnd.github+json","User-Agent":"AgentRelay-SourceEvidence",
             "X-GitHub-Api-Version":"2022-11-28"}
    token=os.getenv("WORK_CI_TOKEN","").strip()
    if token:
        headers["Authorization"]="Bearer "+token
    request=Request("https://api.github.com/repos/"+repo+"/git/blobs/"+blob,headers=headers,method="GET")
    for attempt in range(1,MAX_READ_ATTEMPTS+1):
        if not permitted() or (audit and not audit(blob,attempt,None,None,None)):
            raise BlobReadError("grant_or_checkpoint_changed")
        reason,code,delay,raw="blob_response_invalid",None,None,None
        try:
            with build_opener(_NoRedirect()).open(request,timeout=8) as response:
                code=response.status
                data=response.read(MAX_HTTP_BYTES+1)
            if len(data)>MAX_HTTP_BYTES:
                reason="size_limit"
            elif not permitted():
                reason="grant_or_checkpoint_changed"
            else:
                value=json.loads(data)
                if (isinstance(value,dict) and value.get("encoding")=="base64"
                        and type(value.get("size")) is int and 0<=value["size"]<=MAX_FILE_BYTES
                        and isinstance(value.get("content"),str)):
                    decoded=base64.b64decode(value["content"].replace("\n","").replace("\r",""),validate=True)
                    if value.get("sha")!=blob or len(decoded)!=value["size"] or git_blob(decoded)!=blob:
                        reason="blob_invalid"
                    else:
                        raw,reason=decoded,"observed"
        except HTTPError as exc:
            code=exc.code
            try:
                reason,delay=_http_failure(exc)
            finally:
                exc.close()
        except (URLError,OSError,IncompleteRead):
            reason="blob_network"
        except (ValueError,TypeError,RecursionError):
            reason="blob_response_invalid"
        transient=reason in ("blob_network","blob_server_error","blob_rate_limited")
        delay=delay if delay is not None else (1 if attempt==1 else 3)
        next_at=math.ceil(time.time()+delay) if transient else None
        if audit and not audit(blob,attempt,reason,code,next_at):
            raise BlobReadError("grant_or_checkpoint_changed")
        if reason=="observed":
            return raw
        if not transient or attempt==MAX_READ_ATTEMPTS or delay>MAX_BACKOFF:
            raise BlobReadError(reason)
        if not _wait(delay,permitted):
            raise BlobReadError("grant_or_checkpoint_changed")
    raise BlobReadError("blob_unavailable")


def observe(cp,*,permitted,audit=None):
    repo=cp["repository"]
    identity=read_commit_identity(repo,cp["commit_sha"],permitted=permitted)
    if identity is None:
        return None,"identity_unavailable"
    if (identity.get("sha")!=cp["commit_sha"] or identity.get("tree")!=cp["commit_tree"]
            or identity.get("parents")!=[cp["parent_sha"]]):
        return None,"identity_mismatch"
    tree=_tree_entries(repo,cp["commit_tree"],permitted=permitted)
    if tree is None or not permitted():
        return None,"tree_unavailable"
    total=0
    for item in cp["paths"]:
        e=tree.get(item["path"]) or {}
        if (e.get("type")!="blob" or e.get("mode") not in ("100644","100755")
                or e.get("sha")!=item["git_blob_sha"] or type(e.get("size")) is not int
                or e["size"]<0):
            return None,"tree_mismatch"
        total+=e["size"]
        if e["size"]>MAX_FILE_BYTES or total>MAX_TOTAL_BYTES:
            return None,"size_limit"
    files=[]
    cache={}
    for item in cp["paths"]:
        if not permitted():
            return None,"grant_or_checkpoint_changed"
        try:
            kwargs={"permitted":permitted}
            if audit is not None:
                kwargs["audit"]=audit
            key=item["git_blob_sha"]
            if key not in cache:
                cache[key]=read_blob(repo,key,**kwargs)
            raw=cache[key]
        except BlobReadError as exc:
            return None,exc.reason
        if raw is None:
            return None,"blob_unavailable"
        if len(raw)!=tree[item["path"]]["size"]:
            return None,"blob_invalid"
        try:
            files.append(text_record(item["path"],item["git_blob_sha"],raw))
        except ValueError as exc:
            return None,str(exc)
    o=dict(schema_version=1,request_sha256=digest(cp),commit_sha=cp["commit_sha"],
           total_bytes=total,files=files)
    if not permitted():
        return None,"grant_or_checkpoint_changed"
    return o,""


def valid_observation(cp,o):
    try:
        if (not isinstance(o,dict) or set(o)!={"schema_version","request_sha256","commit_sha","total_bytes","files"}
                or type(o["schema_version"]) is not int or o["schema_version"]!=1
                or o["request_sha256"]!=digest(cp) or o["commit_sha"]!=cp["commit_sha"]
                or not isinstance(o["files"],list) or len(o["files"])!=len(cp["paths"])
                or len(json.dumps(o,ensure_ascii=False).encode("utf-8"))>MAX_STORED_BYTES):
            return False
        total=0
        for item,f in zip(cp["paths"],o["files"]):
            if not isinstance(f,dict) or not isinstance(f.get("content"),str):
                return False
            raw=f["content"].encode("utf-8")
            if f!=text_record(item["path"],item["git_blob_sha"],raw):
                return False
            total+=len(raw)
        return type(o["total_bytes"]) is int and total==o["total_bytes"]<=MAX_TOTAL_BYTES
    except (ValueError,TypeError,KeyError,UnicodeError,RecursionError):
        return False


def read_rows(db,mid):
    out=[]
    for no,chat,msg,owner,body,checksum,state,claimed,ended,reason,observation,od in db.execute(
        """SELECT task_no,chat_id,message_id,owner_user_id,request_body,request_sha256,state,
           claimed_at,ended_at,reason,observation_body,observation_sha256
           FROM mission_source_evidence WHERE mission_id=? ORDER BY task_no""",(mid,)):
        cp=json.loads(body)
        o=json.loads(observation) if observation else None
        if (digest(cp)!=checksum or cp["mission_id"]!=mid or cp["task_no"]!=no
                or (state=="observed")!=(o is not None)
                or (o is not None and (digest(o)!=od or not valid_observation(cp,o)))):
            raise ValueError("source evidence digest mismatch")
        out.append(dict(request=cp,state=state,chat_id=chat,message_id=msg,owner_user_id=owner,
            claimed_at=claimed,ended_at=ended,reason=reason,observation=o,observation_sha256=od))
    return out


def current_bundle(m):
    rows=m.get("source_evidence",[]) if m else []
    if not rows:
        return None
    row=rows[-1]
    if (row["state"]!="observed" or row["request"]!=checkpoint(m)
            or row.get("owner_user_id")!=m.get("owner_user_id") or row.get("chat_id")!=m.get("chat_id")
            or not valid_observation(row["request"],row["observation"])
            or digest(row["observation"])!=row["observation_sha256"]):
        return None
    return row


def status(m):
    if not m:
        return "Миссий пока нет."
    rows=m.get("source_evidence",[])
    if not rows:
        return "Source Evidence · not_observed"
    row=rows[-1]
    o=row.get("observation") or {}
    provenance=" · automatic" if m.get("evidence_policy") and row["message_id"]==m["message_id"] else ""
    lines=["Source Evidence · "+row["state"]+" · read-only Git blobs"+provenance,
           "Mission: "+m["mission_id"],"Commit: "+row["request"]["commit_sha"],
           "Current checkpoint: "+("matches" if row["request"]==checkpoint(m) else "stale")]
    recovery=m.get("source_recovery")
    if recovery:
        lines.extend(["Recovery: owner-authorized · attempt 2/2",
            "Previous: "+recovery["prior"]["state"]+" · "+recovery["prior"]["reason"],
            "Recovery digest: "+recovery["authority_sha256"]])
    attempts=m.get("source_reads",[])
    if attempts:
        lines.append("Blob HTTP attempts: "+str(len(attempts)))
        for a in attempts[-8:]:
            lines.append(a["blob_sha"][:10]+" #"+str(a["attempt"])+" · "+
                (a["outcome"] or "interrupted_or_pending")+" · HTTP "+str(a["http_status"] or "-"))
            if a["outcome"]=="blob_rate_limited" and a["next_at"]:
                from datetime import datetime,timezone
                lines.append("  Not before UTC: "+datetime.fromtimestamp(a["next_at"],timezone.utc).isoformat())
    if row.get("reason"):
        lines.append("Reason: "+row["reason"])
    if o:
        lines.append(f"Files: {len(o['files'])} · bytes: {o['total_bytes']}")
        for f in o["files"]:
            lines.extend([f"{f['path']} · {f['size']} B · {f['git_blob_sha']}",
                          "  Content SHA-256: "+f["content_sha256"]])
        lines.append("Bundle digest: "+row["observation_sha256"])
    lines.append("Текст не исполнялся. Не подтверждает семантику, тесты или текущий HEAD. Не разрешает завершение.")
    return "\n".join(lines)
