"""NA-07.6.5.1: exact Git tree observations, not semantic regression proof."""
from __future__ import annotations

import json
import re

from artifact_registry import _tree_entries, _path
from feedback_loop import read_commit_identity
from mission_continuation import digest

MAX_ENTRIES=20000
MAX_SAMPLES=12
GROUPS=("tests","verification_config","other")
CHANGES=("added","modified","removed","unchanged")
REASONS=("commit_identity_unavailable","commit_identity_mismatch","tree_unavailable",
         "tree_invalid_or_over_limit","unexpected_error")


def initialize_regression(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mission_regression (
        mission_id TEXT NOT NULL, task_no INTEGER NOT NULL CHECK(task_no BETWEEN 1 AND 30),
        request_body TEXT NOT NULL, request_sha256 TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('claimed','observed','unavailable','interrupted','discarded')),
        claimed_at INTEGER NOT NULL, ended_at INTEGER, reason TEXT,
        observation_body TEXT, observation_sha256 TEXT,
        PRIMARY KEY(mission_id,task_no))""")


def sha(value):
    return isinstance(value,str) and re.fullmatch(r"[0-9a-f]{40}",value) is not None


def candidates(mission):
    if not mission or mission["status"]!="active" or mission.get("base_required") is not True:
        return []
    i=mission.get("integration") or {}
    branch=mission.get("integration_branch")
    if (branch!="agentrelay/"+mission["agent_id"]+"/mission-"+mission["mission_id"]
            or i.get("repository")!=mission["repository"] or i.get("branch")!=branch):
        return []
    parent,tree=i.get("initial_base_sha"),i.get("base_tree")
    proofs=i.get("lineage") or []
    result=[]
    for n,t in enumerate(mission.get("task_ledger",[]),1):
        r=t.get("result") or {}
        p=t.get("lineage") or {}
        if (n>len(proofs) or t["task_no"]!=n or t["state"]!="returned"
                or t["depends_on_task_no"]!=(n-1 if n>1 else None)
                or t["branch"]!=branch or t["base_sha"]!=parent
                or t["work_status"] not in ("completed","needs_review")
                or r.get("work_status")!=t["work_status"] or r.get("remote_verified") is not True
                or r.get("lineage_status")!="verified" or r.get("lineage")!=p
                or r.get("commit_sha")!=p.get("commit_sha")
                or r.get("work_id")!=t["work_id"] or r.get("event_id")!=t["event_id"]
                or not re.fullmatch(r"[0-9a-f]{32}",t.get("event_id") or "")
                or r.get("mission_id")!=mission["mission_id"] or r.get("repository")!=mission["repository"]
                or r.get("project")!=mission["project"] or r.get("branch")!=branch
                or r.get("proposal_sha256")!=t["proposal_sha256"]
                or p.get("parent_sha")!=parent or proofs[n-1]!={**p,"work_id":t["work_id"]}
                or not all(sha(x) for x in (parent,tree,p.get("commit_sha"),p.get("tree_sha")))
                or parent==p["commit_sha"] or tree==p["tree_sha"]):
            break
        result.append(dict(schema_version=1,mission_id=mission["mission_id"],generation=mission["generation"],
            repository=mission["repository"],branch=branch,task_no=n,work_id=t["work_id"],
            event_id=t["event_id"],proposal_sha256=t["proposal_sha256"],
            parent_sha=parent,parent_tree=tree,commit_sha=p["commit_sha"],commit_tree=p["tree_sha"]))
        parent,tree=p["commit_sha"],p["tree_sha"]
    return result


def classify(path):
    p=path.casefold()
    parts=p.split("/")
    name=parts[-1]
    if (p.startswith((".github/workflows/",".github/actions/")) or name in
        ("pyproject.toml","setup.cfg","tox.ini","pytest.ini","conftest.py","noxfile.py","setup.py",
         "package.json","package-lock.json","uv.lock","poetry.lock","pipfile","pipfile.lock",
         "makefile",".gitlab-ci.yml","jenkinsfile","azure-pipelines.yml",".coveragerc")
        or name.startswith(("requirements","constraints","jest.config.","vitest.config.","playwright.config."))):
        return "verification_config"
    if (any(x in ("test","tests","__tests__","spec","specs") for x in parts[:-1])
            or name.startswith("test_") or name.endswith(("_test.py","_test.go",".test.js",".test.ts",
                ".test.jsx",".test.tsx",".spec.js",".spec.ts",".spec.jsx",".spec.tsx"))):
        return "tests"
    return "other"


def normalize_tree(entries):
    if not isinstance(entries,dict) or len(entries)>MAX_ENTRIES:
        raise ValueError("tree over limit or unavailable")
    out={}
    modes={"tree":{"040000"},"blob":{"100644","100755","120000"},"commit":{"160000"}}
    for path,e in entries.items():
        if (not isinstance(path,str) or not 1<=len(path)<=4096
                or any(not p or p in (".","..") for p in path.split("/"))
                or not isinstance(e,dict) or e.get("path")!=path or not sha(e.get("sha"))
                or e.get("type") not in modes or e.get("mode") not in modes[e["type"]]):
            raise ValueError("invalid tree entry")
        if e["type"]!="tree":
            out[path]=[e["type"],e["mode"],e["sha"]]
    return out


def compare_trees(before,after):
    a,b=normalize_tree(before),normalize_tree(after)
    stats={g:{c:0 for c in CHANGES} for g in GROUPS}
    samples={g:[] for g in GROUPS}
    records={g:[] for g in GROUPS}
    for path in sorted(a.keys()|b.keys()):
        old,new=a.get(path),b.get(path)
        change="added" if old is None else "removed" if new is None else "unchanged" if old==new else "modified"
        group=classify(path)
        stats[group][change]+=1
        records[group].append([path,change,old,new])
    for group,rows in records.items():
        for path,change,old,new in sorted(rows,key=lambda r:r[1]=="unchanged"):
            if (change=="unchanged" and group=="other") or not _path(path):
                continue
            if len(samples[group])>=MAX_SAMPLES:
                break
            samples[group].append(dict(path=path,change=change,before=old,after=new))
    return dict(schema_version=1,classification="path_heuristic_v1",
        parent_leaf_count=len(a),commit_leaf_count=len(b),
        parent_leaves_sha256=digest(a),commit_leaves_sha256=digest(b),
        groups={g:dict(counts=stats[g],comparison_sha256=digest(records[g]),samples=samples[g])
                for g in GROUPS})


def observe(cp, *, permitted):
    repo=cp["repository"]
    parent=read_commit_identity(repo,cp["parent_sha"],permitted=permitted)
    child=read_commit_identity(repo,cp["commit_sha"],permitted=permitted)
    if parent is None or child is None:
        return None,"commit_identity_unavailable"
    if (parent.get("sha")!=cp["parent_sha"] or parent.get("tree")!=cp["parent_tree"]
            or child.get("sha")!=cp["commit_sha"] or child.get("tree")!=cp["commit_tree"]
            or child.get("parents")!=[cp["parent_sha"]]):
        return None,"commit_identity_mismatch"
    a=_tree_entries(repo,cp["parent_tree"],permitted=permitted)
    b=_tree_entries(repo,cp["commit_tree"],permitted=permitted)
    if a is None or b is None or not permitted():
        return None,"tree_unavailable"
    try:
        return compare_trees(a,b),""
    except (ValueError,TypeError):
        return None,"tree_invalid_or_over_limit"


def read_regression(db,mid):
    rows=db.execute("""SELECT request_body,request_sha256,state,claimed_at,ended_at,reason,
        observation_body,observation_sha256 FROM mission_regression WHERE mission_id=? ORDER BY task_no""",(mid,))
    out=[]
    for req,checksum,state,claimed,ended,reason,body,obs_digest in rows:
        cp=json.loads(req)
        observation=json.loads(body) if body else None
        if digest(cp)!=checksum or (observation is not None and digest(observation)!=obs_digest):
            raise ValueError("regression evidence digest mismatch")
        out.append(dict(request=cp,state=state,claimed_at=claimed,ended_at=ended,reason=reason,
                        observation=observation,observation_sha256=obs_digest))
    return out


def compact_observations(mission):
    return [dict(task_no=r["request"]["task_no"],parent_sha=r["request"]["parent_sha"],
                 commit_sha=r["request"]["commit_sha"],state=r["state"],reason=r["reason"],
                 groups={g:v["counts"] for g,v in r["observation"]["groups"].items()}
                 if r["observation"] else None,observation_sha256=r["observation_sha256"])
            for r in mission.get("regression_evidence",[])]


def regression_status(mission, task_no=None):
    if not mission:
        return "Миссий пока нет."
    rows=mission.get("regression_evidence",[])
    lines=["Regression Evidence · Git tree metadata · path heuristics"]
    for t in mission.get("task_ledger",[]):
        n=t["task_no"]
        if task_no is not None and n!=task_no:
            continue
        r=next((r for r in rows if r["request"]["task_no"]==n),None)
        if not r:
            lines.append(f"Task {n} · not_observed")
            continue
        cp=r["request"]
        lines.append(f"Task {n} · {cp['parent_sha'][:7]} → {cp['commit_sha'][:7]} · {r['state']}")
        if not r["observation"]:
            lines.append(r["reason"] or "pending")
            continue
        for group,g in r["observation"]["groups"].items():
            c=g["counts"]
            lines.append(f"{group}: +{c['added']} ~{c['modified']} -{c['removed']} ={c['unchanged']}")
            if task_no is not None:
                for item in g["samples"][:4]:
                    lines.append(f"  {item['change']} · {item['path'][:100]}")
                    if group=="tests" and item["before"]==item["after"] and item["before"]:
                        lines.append("  identical Git object: "+item["before"][2])
        if task_no is not None:
            lines.append("Digest: "+r["observation_sha256"])
    lines.append("Не доказательство семантики тестов, их запуска или актуального HEAD.")
    return "\n".join(lines)
