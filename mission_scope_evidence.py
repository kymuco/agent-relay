"""Complete bounded per-commit path deltas, not a semantic scope verdict."""
from __future__ import annotations
import json
from mission_continuation import digest
from mission_regression import candidates, normalize_tree, compare_trees, classify, sha, GROUPS
from mission_source_evidence import candidate as source_candidate, checkpoint as source_checkpoint
from mission_manifest import build_manifest
from artifact_registry import _tree_entries
from feedback_loop import read_commit_identity

SECONDS=3600
MAX_CHANGES=256
MAX_BYTES=96000
REASONS=frozenset(("identity_unavailable","identity_mismatch","tree_unavailable",
    "comparison_mismatch","change_limit","invalid_tree","unexpected_error","grant_or_checkpoint_changed"))


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mission_scope_evidence (
        mission_id TEXT PRIMARY KEY,chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,
        owner_user_id INTEGER NOT NULL,request_body TEXT NOT NULL,request_sha256 TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('claimed','observed','unavailable','discarded','interrupted')),
        claimed_at INTEGER NOT NULL,ended_at INTEGER,reason TEXT,observation_body TEXT,observation_sha256 TEXT,
        UNIQUE(chat_id,message_id))""")


def checkpoint(m):
    if not m:
        return None
    source=source_checkpoint(m)
    manifest=build_manifest(m)
    if not source or not manifest or manifest["consistency"]!="consistent" or manifest["coverage"]!="observed":
        return None
    cps=candidates({**m,"status":"active"})
    rows=m.get("regression_evidence",[])
    if not cps or len(cps)!=len(rows) or len(cps)!=len(m.get("task_ledger",[])):
        return None
    commits=[]
    for cp,r in zip(cps,rows):
        o=r.get("observation")
        if r["state"]!="observed" or r["request"]!=cp or not o or digest(o)!=r["observation_sha256"]:
            return None
        commits.append(dict(task_no=cp["task_no"],parent_sha=cp["parent_sha"],parent_tree=cp["parent_tree"],
            commit_sha=cp["commit_sha"],commit_tree=cp["commit_tree"],comparison_sha256=digest(o),
            parent_leaves_sha256=o["parent_leaves_sha256"],commit_leaves_sha256=o["commit_leaves_sha256"],
            counts={g:o["groups"][g]["counts"] for g in GROUPS}))
    return dict(schema_version=1,mission_id=m["mission_id"],generation=m["generation"],
        repository=m["repository"],project=m["project"],branch=source["branch"],
        commit_sha=source["commit_sha"],manifest_sha256=manifest["manifest_sha256"],
        intent_sha256=manifest["intent_sha256"],reference_paths=sorted(x["path"] for x in source["paths"]),
        reference_kind="required_artifact_paths_not_original_allowlist",commits=commits,
        budget_limits={k:m[k] for k in ("max_tasks","max_worker_turns","max_decisions")},
        task_budget_used={k:m[k] for k in ("used_tasks","used_worker_turns")})


def candidate(m,policy,owner,now):
    if (not m or m.get("status") not in ("active","expired") or not policy.execution_enabled
            or owner!=m.get("owner_user_id") or owner not in policy.owners
            or m.get("chat_id")!=policy.chat_id or m.get("generation")!=policy.generation
            or policy.projects.get(m.get("project"))!=m.get("repository")):
        return None
    if m["status"]=="expired":
        if (m.get("end_reason")!="deadline_reached" or type(m.get("ended_at")) is not int
                or not m["expires_at"]<=m["ended_at"]<=now):
            return None
    elif not m["created_at"]<=now<m["expires_at"]:
        return None
    if any(r["state"]=="claimed" for r in m.get("source_evidence",[])+m.get("test_evidence",[])):
        return None
    if not source_candidate({**m,"status":"active"},policy,owner):
        return None
    return checkpoint(m)


def request(m,cp,raw,*,owner,message,now,automatic=False):
    deadline=now+SECONDS if m["status"]=="expired" else min(now+SECONDS,m["expires_at"])
    return dict(checkpoint=cp,authority=dict(mode="automatic_active_read_only" if automatic else "post_expiry_read_only" if m["status"]=="expired" else "active_read_only",
        owner_user_id=owner,chat_id=m["chat_id"],message_id=message,authorized_at=now,deadline=deadline,
        original_grant_sha256=digest(json.loads(raw)),original_expires_at=m["expires_at"],
        original_status=m["status"],original_ended_at=m.get("ended_at"),used_decisions_at_claim=m["used_decisions"],
        scope_reads=1,developer_turns=0,local_execution=False,repository_writes=False,reactivate=False))


def bound(m,req):
    a=req["authority"]
    return bool(req["checkpoint"]==checkpoint(m)
        and a["owner_user_id"]==m["owner_user_id"] and a["chat_id"]==m["chat_id"]
        and a["original_expires_at"]==m["expires_at"])


def live(m,req,policy,now):
    if not m:
        return False
    a=req["authority"]
    return bool(a["authorized_at"]<=now<a["deadline"] and a["original_status"]==m["status"]
        and a["original_ended_at"]==m.get("ended_at")
        and candidate(m,policy,a["owner_user_id"],now)==req["checkpoint"] and bound(m,req))


def claim_live(m,req,policy,now):
    r=(m or {}).get("scope_evidence") or {}
    return bool(r.get("state")=="claimed" and r.get("request")==req and live(m,req,policy,now))


def delta(before,after):
    a,b=normalize_tree(before),normalize_tree(after)
    return [dict(path=p,before=a.get(p),after=b.get(p),change="added" if p not in a else
        "removed" if p not in b else "modified") for p in sorted(a.keys()|b.keys()) if a.get(p)!=b.get(p)]


def _observation(req,commits):
    ref=set(req["checkpoint"]["reference_paths"])
    paths=sorted({r["path"] for c in commits for r in c["changes"]})
    return dict(schema_version=1,request_sha256=digest(req),commits=commits,
        changed_paths=paths,outside_reference_paths=[p for p in paths if p not in ref],
        total_changes=sum(len(c["changes"]) for c in commits),
        completeness="all_changed_leaf_paths_per_commit",
        scope_verdict="not_evaluated")


def observe(req,*,permitted):
    cp=req["checkpoint"]
    repo=cp["repository"]
    commits=[]
    tree_cache={}
    total=0
    for c in cp["commits"]:
        if not permitted():
            return None,"grant_or_checkpoint_changed"
        for key in ("parent","commit"):
            ident=read_commit_identity(repo,c[key+"_sha"],permitted=permitted)
            if ident is None:
                return None,"identity_unavailable"
            if (ident.get("sha")!=c[key+"_sha"] or ident.get("tree")!=c[key+"_tree"]
                    or (key=="commit" and ident.get("parents")!=[c["parent_sha"]])):
                return None,"identity_mismatch"
            tree=c[key+"_tree"]
            if tree not in tree_cache:
                entries=_tree_entries(repo,tree,permitted=permitted)
                if entries is None:
                    return None,"tree_unavailable"
                tree_cache[tree]=entries
        a,b=tree_cache[c["parent_tree"]],tree_cache[c["commit_tree"]]
        try:
            comparison=compare_trees(a,b)
            changes=delta(a,b)
        except (ValueError,TypeError):
            return None,"invalid_tree"
        if digest(comparison)!=c["comparison_sha256"]:
            return None,"comparison_mismatch"
        total+=len(changes)
        if total>MAX_CHANGES:
            return None,"change_limit"
        commits.append(dict(task_no=c["task_no"],parent_sha=c["parent_sha"],commit_sha=c["commit_sha"],
            comparison_sha256=c["comparison_sha256"],changes=changes))
        # Only adjacent trees are needed.
        tree_cache={c["commit_tree"]:b}
    o=_observation(req,commits)
    if not permitted():
        return None,"grant_or_checkpoint_changed"
    if not valid_observation(req,o):
        return None,"change_limit"
    return o,""


def valid_observation(req,o):
    try:
        if not isinstance(o,dict) or len(json.dumps(o,ensure_ascii=False).encode("utf-8"))>MAX_BYTES:
            return False
        commits=o["commits"]
        expected=req["checkpoint"]["commits"]
        if not isinstance(commits,list) or len(commits)!=len(expected):
            return False
        for c,e in zip(commits,expected):
            if set(c)!={"task_no","parent_sha","commit_sha","comparison_sha256","changes"} or any(
                    c[k]!=e[k] for k in ("task_no","parent_sha","commit_sha","comparison_sha256")):
                return False
            counts={g:{k:0 for k in ("added","modified","removed")} for g in GROUPS}
            paths=[]
            if not isinstance(c["changes"],list):
                return False
            for r in c["changes"]:
                if set(r)!={"path","before","after","change"}:
                    return False
                p,a,b=r["path"],r["before"],r["after"]
                if (not isinstance(p,str) or not 1<=len(p)<=4096 or any(
                        not x or x in (".","..") for x in p.split("/")) or a==b):
                    return False
                for v in (a,b):
                    if v is not None and (not isinstance(v,list) or len(v)!=3 or not sha(v[2])
                            or (v[0],v[1]) not in (("blob","100644"),("blob","100755"),("blob","120000"),("commit","160000"))):
                        return False
                k="added" if a is None else "removed" if b is None else "modified"
                if r["change"]!=k:
                    return False
                paths.append(p)
                counts[classify(p)][k]+=1
            if paths!=sorted(set(paths)) or any(counts[g][k]!=e["counts"][g][k] for g in GROUPS for k in counts[g]):
                return False
        return o==_observation(req,commits) and o["total_changes"]<=MAX_CHANGES
    except (KeyError,TypeError,ValueError,UnicodeError,RecursionError):
        return False


def read_row(db,mid):
    row=db.execute("""SELECT chat_id,message_id,owner_user_id,request_body,request_sha256,state,
        claimed_at,ended_at,reason,observation_body,observation_sha256
        FROM mission_scope_evidence WHERE mission_id=?""",(mid,)).fetchone()
    if not row:
        return None
    chat,msg,owner,body,checksum,state,claimed,ended,reason,obs,od=row
    req=json.loads(body)
    a=req["authority"]
    raw=db.execute("SELECT grant_body FROM missions WHERE mission_id=?",(mid,)).fetchone()
    o=json.loads(obs) if obs else None
    if (digest(req)!=checksum or req["checkpoint"]["mission_id"]!=mid or
            (a["chat_id"],a["message_id"],a["owner_user_id"])!=(chat,msg,owner)
            or a["authorized_at"]!=claimed or not claimed<a["deadline"]<=claimed+SECONDS
            or not raw or digest(json.loads(raw[0]))!=a["original_grant_sha256"]
            or (state=="observed")!=(o is not None)
            or (o is not None and (digest(o)!=od or not valid_observation(req,o)))):
        raise ValueError("scope evidence digest mismatch")
    return dict(request=req,state=state,claimed_at=claimed,ended_at=ended,reason=reason,
        observation=o,observation_sha256=od)


def current_bundle(m):
    r=(m or {}).get("scope_evidence") or {}
    if (r.get("state")!="observed" or not bound(m,r["request"])
            or not valid_observation(r["request"],r["observation"])
            or digest(r["observation"])!=r["observation_sha256"]):
        return None
    return r


def status(m,page=1):
    r=(m or {}).get("scope_evidence")
    if not r:
        return "Scope Evidence · not_observed"
    cp=r["request"]["checkpoint"]
    lines=["Scope Evidence · "+r["state"]+" · "+r["request"]["authority"]["mode"],
        "Mission: "+cp["mission_id"],"Commit: "+cp["commit_sha"],
        "Checkpoint: "+("matches" if bound(m,r["request"]) else "stale")]
    if r["reason"]:
        lines.append("Reason: "+r["reason"])
    o=r["observation"]
    if o:
        lines.extend([f"Commits: {len(o['commits'])} · changed paths: {len(o['changed_paths'])} · changes: {o['total_changes']}",
            f"Outside required artifacts: {len(o['outside_reference_paths'])}",
            "Bundle digest: "+r["observation_sha256"]])
        rows=[(c["task_no"],x) for c in o["commits"] for x in c["changes"]]
        pages=max(1,(len(rows)+7)//8)
        page=min(max(1,page),pages)
        lines.append(f"Changes: page {page}/{pages}")
        for n,x in rows[(page-1)*8:page*8]:
            p=json.dumps(x["path"],ensure_ascii=False)
            lines.append(f"T{n:02d} · {x['change']} · {p[:180]}")
            lines.append("  "+(x["before"][2] if x["before"] else "-")+" → "+(x["after"][2] if x["after"] else "-"))
    lines.append("Полный список изменённых leaf paths; обязательные артефакты не являются исходным allowlist. Семантика scope не оценена; HEAD не перепроверен.")
    return "\n".join(lines)
