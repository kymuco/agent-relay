"""NA-07.6.5.3: bounded exact-checkpoint project snapshot; no goal certification."""
from __future__ import annotations

import json
import os
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, build_opener

from artifact_registry import _tree_entries, _valid_repo
from feedback_loop import read_commit_identity
from github_ci import _NoRedirect
from mission_continuation import digest
from mission_regression import candidates, compare_trees, sha
from mission_verification import verification_history

REASONS=("head_unavailable","identity_unavailable","identity_mismatch","tree_unavailable",
         "tree_invalid_or_over_limit","unexpected_error")


def initialize_snapshot(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mission_snapshots (
        mission_id TEXT NOT NULL, task_no INTEGER NOT NULL CHECK(task_no BETWEEN 1 AND 30),
        request_body TEXT NOT NULL, request_sha256 TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('claimed','observed','unavailable','interrupted','discarded')),
        claimed_at INTEGER NOT NULL, ended_at INTEGER, reason TEXT,
        observation_body TEXT, observation_sha256 TEXT,
        PRIMARY KEY(mission_id,task_no))""")


def candidate(mission):
    cps=candidates(mission)
    if not cps:
        return None
    integration=mission.get("integration") or {}
    ledger=mission.get("task_ledger",[])
    latest=cps[-1]
    if (len(cps)!=len(ledger) or len(cps)!=len(integration.get("lineage",[]))
            or integration.get("head_sha")!=latest["commit_sha"]
            or integration.get("work_id")!=latest["work_id"]
            or integration.get("event_id")!=latest["event_id"]
            or integration.get("state") not in ("observed_head","needs_review")
            or integration.get("lineage_state")!="verified"):
        return None
    history=verification_history(mission)
    effective=history[-1]["observations"][-1]
    if effective["commit_sha"]!=latest["commit_sha"]:
        # Legacy event-only results can still have verified lineage; do not
        # invent artifact requests or test results from missing metadata.
        effective=dict(artifacts=[],result_sha256=digest(ledger[-1].get("result")))
    required={a["path"] for a in history[-1]["required_repository_artifacts"]}
    recorded={a["path"]:a for a in effective["artifacts"] if a["source"]=="github_repository"}
    artifacts=[dict(path=p,recorded_blob=(recorded[p]["git_blob_sha"]
        if p in recorded and recorded[p]["status"]=="available" else None)) for p in sorted(required)]
    return dict(schema_version=1,mission_id=latest["mission_id"],generation=latest["generation"],
        repository=latest["repository"],branch=latest["branch"],task_no=latest["task_no"],
        work_id=latest["work_id"],event_id=latest["event_id"],base_sha=cps[0]["parent_sha"],
        base_tree=cps[0]["parent_tree"],commit_sha=latest["commit_sha"],commit_tree=latest["commit_tree"],
        parent_sha=latest["parent_sha"],lineage_sha256=digest(cps),
        result_sha256=digest(ledger[-1]["result"]),required_artifacts=artifacts)


def read_head(repo,branch,*,permitted):
    """Exact GitHub ref GET. 404/transport errors are unknown, never absence proof."""
    if not _valid_repo(repo) or not permitted():
        return None
    ref="refs/heads/"+branch
    headers={"Accept":"application/vnd.github+json","User-Agent":"AgentRelay-Snapshot",
             "X-GitHub-Api-Version":"2022-11-28"}
    token=os.getenv("WORK_CI_TOKEN","").strip()
    if token:
        headers["Authorization"]="Bearer "+token
    request=Request("https://api.github.com/repos/"+repo+"/git/ref/heads/"+quote(branch,safe="/"),
                    headers=headers,method="GET")
    try:
        with build_opener(_NoRedirect()).open(request,timeout=8) as response:
            data=response.read(65537)
        if len(data)>65536 or not permitted():
            return None
        value=json.loads(data)
        obj=value.get("object") if isinstance(value,dict) else None
        if (not isinstance(obj,dict) or value.get("ref")!=ref or obj.get("type")!="commit"
                or not sha(obj.get("sha"))):
            return None
        return obj["sha"]
    except HTTPError as exc:
        exc.close()
        return None
    except (OSError,ValueError,TypeError,RecursionError):
        return None


def observe(cp,*,permitted):
    repo,branch,expected=cp["repository"],cp["branch"],cp["commit_sha"]
    before=read_head(repo,branch,permitted=permitted)
    if before is None:
        return None,"head_unavailable"
    if before!=expected:
        return dict(head_state="mismatch",head_before=before,head_after=None,
                    comparison=None,required_artifacts=[]),""
    base=read_commit_identity(repo,cp["base_sha"],permitted=permitted)
    head=read_commit_identity(repo,expected,permitted=permitted)
    if base is None or head is None:
        return None,"identity_unavailable"
    if (base.get("sha")!=cp["base_sha"] or base.get("tree")!=cp["base_tree"]
            or head.get("sha")!=expected or head.get("tree")!=cp["commit_tree"]
            or head.get("parents")!=[cp["parent_sha"]]):
        return None,"identity_mismatch"
    a=_tree_entries(repo,cp["base_tree"],permitted=permitted)
    b=_tree_entries(repo,cp["commit_tree"],permitted=permitted)
    if a is None or b is None or not permitted():
        return None,"tree_unavailable"
    try:
        comparison=compare_trees(a,b)
    except (ValueError,TypeError):
        return None,"tree_invalid_or_over_limit"
    artifacts=[]
    for item in cp["required_artifacts"]:
        path,recorded=item["path"],item["recorded_blob"]
        e=b.get(path)
        regular=bool(e and e["type"]=="blob" and e["mode"] in ("100644","100755"))
        blob=e["sha"] if regular else None
        state=("missing" if e is None else "not_regular_file" if not regular else
               "present_unrecorded" if recorded is None else "matches" if blob==recorded else "differs")
        artifacts.append(dict(path=path,state=state,git_blob_sha=blob,recorded_blob=recorded))
    after=read_head(repo,branch,permitted=permitted)
    if after is None or not permitted():
        return None,"head_unavailable"
    if after!=expected:
        return dict(head_state="changed_during_read",head_before=before,head_after=after,
                    comparison=None,required_artifacts=[]),""
    return dict(head_state="matched_at_both_reads",head_before=before,head_after=after,
                comparison=comparison,required_artifacts=artifacts),""


def read_snapshots(db,mid):
    rows=db.execute("""SELECT request_body,request_sha256,state,claimed_at,ended_at,reason,
        observation_body,observation_sha256 FROM mission_snapshots WHERE mission_id=? ORDER BY task_no""",(mid,))
    out=[]
    for req,checksum,state,claimed,ended,reason,body,obs_digest in rows:
        cp=json.loads(req)
        observation=json.loads(body) if body else None
        if digest(cp)!=checksum or (observation is not None and digest(observation)!=obs_digest):
            raise ValueError("snapshot evidence digest mismatch")
        out.append(dict(request=cp,state=state,claimed_at=claimed,ended_at=ended,reason=reason,
                        observation=observation,observation_sha256=obs_digest))
    return out


def compact_snapshot(mission):
    rows=mission.get("project_snapshots",[]) if mission else []
    if not rows:
        return None
    row=rows[-1]
    cp=row["request"]
    o=row["observation"] or {}
    compare=o.get("comparison") or {}
    artifacts=o.get("required_artifacts",[])
    counts={s:sum(a["state"]==s for a in artifacts) for s in
            ("matches","differs","missing","not_regular_file","present_unrecorded")}
    # A recorded snapshot is current only relative to the ledger, not a live ref.
    latest=mission.get("task_ledger",[])
    current=bool(latest and latest[-1]["task_no"]==cp["task_no"]
        and (mission.get("integration") or {}).get("head_sha")==cp["commit_sha"]
        and digest(latest[-1].get("result"))==cp["result_sha256"])
    return dict(task_no=cp["task_no"],base_sha=cp["base_sha"],commit_sha=cp["commit_sha"],
        commit_tree=cp["commit_tree"],state=row["state"],reason=row["reason"],
        matches_latest_ledger=current,observed_at_epoch=row["ended_at"],
        head_state=o.get("head_state"),head_before=o.get("head_before"),head_after=o.get("head_after"),
        groups={g:v["counts"] for g,v in compare.get("groups",{}).items()},
        final_leaves_sha256=compare.get("commit_leaves_sha256"),
        required_count=len(cp["required_artifacts"]),artifact_counts=counts,
        result_sha256=cp["result_sha256"],observation_sha256=row["observation_sha256"])


def snapshot_status(mission):
    if not mission:
        return "Миссий пока нет."
    s=compact_snapshot(mission)
    if not s:
        return "Final Project Snapshot · not_observed"
    row=mission["project_snapshots"][-1]
    lines=["Final Project Snapshot · read-only Git metadata",
           f"Task {s['task_no']} · {s['state']} · {s['head_state'] or s['reason'] or 'pending'}",
           f"Base: {s['base_sha']}",f"Expected HEAD: {s['commit_sha']}",
           f"Observed HEAD: {s['head_before'] or '-'} → {s['head_after'] or '-'}",
           f"Latest ledger: {'matches' if s['matches_latest_ledger'] else 'stale'}"]
    if s["observed_at_epoch"] is not None:
        from datetime import datetime, timezone
        lines.append("Observed at: "+datetime.fromtimestamp(s["observed_at_epoch"],timezone.utc).isoformat())
    for group,c in s["groups"].items():
        lines.append(f"{group}: +{c['added']} ~{c['modified']} -{c['removed']} ={c['unchanged']}")
    lines.append("Required repo artifacts: "+str(s["required_count"]))
    for item in (row["observation"] or {}).get("required_artifacts",[])[:8]:
        lines.append(f"  {item['state']} · {item['path'][:100]} · {item['git_blob_sha'] or '-'}")
    if s["groups"]:
        lines.append("Final tree digest: "+s["final_leaves_sha256"])
        lines.append("Latest result digest: "+s["result_sha256"])
    if s["observation_sha256"]:
        lines.append("Snapshot digest: "+s["observation_sha256"])
    lines.append("Исторический снимок: не подтверждает текущий HEAD, содержимое файлов, повторный запуск тестов или достижение цели.")
    return "\n".join(lines)
