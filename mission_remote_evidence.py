"""SEC-02f5a: read-only remote evidence identity contract.

Trusted Host journal inputs only. No scheduler, new grant, local execution,
semantic verdict, or completion authority. A cloud CI pass is an observed
workflow result, not structured unittest evidence or verifier independence.
"""
from dataclasses import asdict
import sqlite3

from capability_gateway import Grant
from collaboration_protocol import decode, encode, manifest_digest
from collaboration_tasks import valid_origin
from mission_continuation import digest
from mission_gateway import MissionBinding
from mission_manifest import build_manifest, _comparison_valid
from mission_regression import CHANGES, GROUPS, classify, sha
from mission_snapshot import candidate as snapshot_candidate
from mission_source_evidence import (text_path, MAX_FILES, observe as observe_source,
    valid_observation as valid_source_observation, read_blob, text_record,
    BlobReadError, MAX_TOTAL_BYTES, MAX_STORED_BYTES)
import json
from mission_verification import verification_history

SCHEMA="mission.remote_evidence.v1"


def changed_paths(comparison,allowed):
    """Complete changed leaves or None. Counts must match bounded samples.

    No deletions, symlinks, submodules, executable mode changes or paths
    outside the original grant. Unchanged samples need not be complete.
    """
    if not _comparison_valid(comparison):
        return None
    out={}
    for group in GROUPS:
        entry=comparison["groups"][group]
        counts={k:0 for k in CHANGES if k!="unchanged"}
        seen=set()
        samples=entry.get("samples")
        if not isinstance(samples,list):
            return None
        for row in samples:
            if not isinstance(row,dict) or set(row)!={"path","change","before","after"}:
                return None
            path,change,old,new=(row[k] for k in ("path","change","before","after"))
            if not isinstance(path,str) or path in seen or classify(path)!=group:
                return None
            seen.add(path)
            if change=="unchanged":
                if old!=new or old is None:
                    return None
                continue
            if (change not in ("added","modified") or path not in allowed or path in out
                    or not text_path(path) or not isinstance(new,list) or len(new)!=3
                    or new[0]!="blob" or new[1]!="100644" or not sha(new[2])):
                return None
            if change=="added":
                if old is not None:
                    return None
            elif (not isinstance(old,list) or len(old)!=3 or old[:2]!=new[:2]
                    or not sha(old[2]) or old[2]==new[2]):
                return None
            counts[change]+=1
            out[path]=dict(path=path,change=change,before_blob=old[2] if old else None,
                           git_blob_sha=new[2])
        if any(counts[k]!=entry["counts"][k] for k in counts):
            return None
    return [out[p] for p in sorted(out)] if 1<=len(out)<=MAX_FILES else None


def evidence_manifest(m):
    """Stable acquisition basis, not the current goal-evaluation manifest.

    Only the first review record is normalized to its original ready state.
    All other ledger, result, snapshot, regression and verification evidence
    still participates in the manifest digest. Never modify the live mission.
    """
    tasks=m.get("task_ledger",[])
    if len(tasks)!=1:
        return None
    t=tasks[0]
    review=t.get("review")
    if not isinstance(review,dict):
        return build_manifest(m)
    if (set(review)!={"state","event_id","decision","reason","claimed_at","checkpoint"}
            or review["state"] not in ("ready","claimed","observed","failed","interrupted","discarded")
            or review["checkpoint"] is not None
            or (review["state"]=="ready" and any(review[k] is not None for k in
                ("event_id","decision","reason","claimed_at")))
            or (review["state"]!="ready" and review["event_id"]!=t.get("event_id"))):
        return None
    ready=dict(state="ready",event_id=None,decision=None,reason=None,claimed_at=None,checkpoint=None)
    return build_manifest({**m,"task_ledger":[{**t,"review":ready}]})


def checkpoint(m,binding,loop,operations):
    """Derive a bounded historical checkpoint from trusted Host records.

    This is NOT a live permission check. The future acquisition lane must
    rederive this checkpoint under the journal and enforce current policy.
    """
    try:
        if type(binding) is not MissionBinding or type(binding.grant) is not Grant:
            return None
        g=binding.grant
        origin=m.get("shared_origin")
        if m.get("agency_origin") is not None:
            from project_gateway_scope import child_contract
            c=child_contract(m)
            if (c is None or c["repository_id"]!=g.repository_id or tuple(c["paths"])!=g.paths
                    or c["base"]["sha"]!=g.base_sha or c["base_tree"]!=binding.base_tree
                    or (m.get("integration") or {}).get("base_ref")!=c["base"]["ref"]):
                return None
        elif (not valid_origin(origin) or not origin.get("dynamic")
                or origin["dynamic"]["repository"]!=g.repository
                or origin["dynamic"]["owner"]!=g.owner or tuple(origin["paths"])!=g.paths):
            return None
        if (not g.valid() or g.authority_id!=binding.mission_id or g.authority_id!=m["mission_id"]
                or g.agent_id!=m["agent_id"] or g.owner!=m["owner_user_id"]
                or g.chat!=m["chat_id"] or g.generation!=m["generation"]
                or g.repository!=m["repository"] or g.branch!=m["integration_branch"]
                or g.created_at!=m["created_at"] or g.expires_at!=m["expires_at"]
                or m.get("renewal") or m.get("max_tasks")!=1 or m.get("max_worker_turns")!=1
                or m.get("used_tasks")!=1 or m.get("used_worker_turns")!=1
                or m.get("merge_allowed") is not False or m.get("scope")!="isolated_branches_only"
                or m.get("semantic_repair")
                or g.operations!=("read_file","create_branch","commit_files")):
            return None
        cp=snapshot_candidate({**m,"status":"active"})
        tasks=m["task_ledger"]
        if (not cp or len(tasks)!=1 or cp["task_no"]!=1 or cp["work_id"]!=binding.work_id
                or cp["base_sha"]!=g.base_sha or cp["parent_sha"]!=g.base_sha
                or cp["base_tree"]!=binding.base_tree or tasks[0]["work_status"]!="completed"):
            return None
        final,tree=cp["commit_sha"],cp["commit_tree"]
        if (not isinstance(loop,dict) or loop.get("state")!="commit_observed"
                or loop.get("reason")!="matching_response_only" or loop.get("execution_verified") is not False
                or loop.get("commit_sha")!=final or loop.get("tree_sha")!=tree):
            return None
        if (not isinstance(operations,list) or not 2<=len(operations)<=g.max_operations
                or [r["ordinal"] for r in operations]!=list(range(1,len(operations)+1))
                or len({r["request_id"] for r in operations})!=len(operations)
                or any(r["state"]!="observed" or not isinstance(r["result"],dict) for r in operations)
                or [r["operation"] for r in operations[-2:]]!=["create_branch","commit_files"]
                or any(r["operation"]!="read_file" for r in operations[:-2])):
            return None
        create,commit=(r["result"] for r in operations[-2:])
        if (create.get("commit_sha")!=g.base_sha or create.get("tree_sha")!=binding.base_tree
                or commit.get("commit_sha")!=final or commit.get("tree_sha")!=tree
                or any(r.get("authority_live_after") is not True
                       or r.get("reason")!="matching_mutation_response" for r in (create,commit))
                or not isinstance(create.get("ref_node_id"),str) or not create["ref_node_id"]
                or create["ref_node_id"]!=commit.get("ref_node_id")):
            return None
        reads={}
        for r in operations[:-2]:
            files=r["result"].get("files")
            if not isinstance(files,list) or len(files)!=1:
                return None
            f=files[0]
            if f["path"] not in g.paths or f["path"] in reads or not sha(f["blob_sha"]):
                return None
            reads[f["path"]]=f["blob_sha"]
        rows=m.get("project_snapshots",[])
        if len(rows)!=1:
            return None
        row=rows[0]
        o=row.get("observation") or {}
        if (row["state"]!="observed" or row["request"]!=cp
                or digest(o)!=row["observation_sha256"]
                or o.get("head_state")!="matched_at_both_reads"
                or o.get("head_before")!=final or o.get("head_after")!=final):
            return None
        manifest=evidence_manifest(m)
        if not manifest or manifest["consistency"]!="consistent" or manifest["coverage"]!="observed":
            return None
        changes=changed_paths(o.get("comparison"),g.paths)
        if not changes or any(c["before_blob"] is not None and reads.get(c["path"])!=c["before_blob"]
                              for c in changes):
            return None
        h=verification_history(m)
        if len(h)!=1 or len(h[0]["observations"])!=1:
            return None
        v=h[0]["observations"][0]
        ci=v.get("ci") or {}
        plan=v.get("plan") or {}
        if (v["state"]!="observed" or v["commit_sha"]!=final or v.get("local") is not None
                or v["result_sha256"]!=cp["result_sha256"]
                or plan.get("route")!="cloud" or plan.get("admission")!="admitted"
                or ci.get("status")!="passed" or ci.get("commit_sha")!=final or not ci.get("run_ids")):
            return None
        source=dict(schema_version=1,mission_id=g.authority_id,generation=g.generation,
            repository=g.repository,branch=g.branch,task_no=1,work_id=binding.work_id,
            event_id=cp["event_id"],commit_sha=final,commit_tree=tree,parent_sha=g.base_sha,
            snapshot_sha256=row["observation_sha256"],manifest_sha256=manifest["manifest_sha256"],
            intent_sha256=manifest["intent_sha256"],
            paths=[dict(path=c["path"],git_blob_sha=c["git_blob_sha"]) for c in changes])
        body=dict(schema=SCHEMA,authority_sha256=g.digest(),binding_sha256=digest(asdict(binding)),
            repository_id=g.repository_id,operations_sha256=digest(operations),loop_sha256=digest(loop),
            allowed_paths=list(g.paths),changed_paths=changes,source_request=source,
            ci=dict(ci),ci_evidence_kind="workflow_status_only",execution_authorized=False,
            semantic_certification=False)
        return {**body,"checkpoint_sha256":digest(body)}
    except (ValueError,TypeError,KeyError,IndexError,AttributeError,RecursionError):
        return None


def read_checkpoint(db,m):
    """Read the original binding and receipts inside a caller-owned journal transaction.

    Caller checks EventJournal identity; no schema changes or writes. A
    missing/legacy/inconsistent record is not eligible remote evidence.
    """
    try:
        mid=m["mission_id"]
        row=db.execute("SELECT work_id,body FROM mission_gateway_bindings WHERE mission_id=?",(mid,)).fetchone()
        if not row:
            return None
        raw=decode(row[1])
        fields=raw["grant"]
        g=Grant(**{**fields,"paths":tuple(fields["paths"]),"operations":tuple(fields["operations"])})
        b=MissionBinding(raw["mission_id"],raw["work_id"],g,raw["base_tree"])
        if row!=(b.work_id,encode(asdict(b))):
            return None
        authority=db.execute("""SELECT digest,body,source_sha256,repository_id,branch
            FROM gateway_authorities WHERE authority_id=?""",(mid,)).fetchone()
        if authority!=(g.digest(),encode(asdict(g)),g.source_sha256,g.repository_id,g.branch):
            return None
        original=db.execute("""SELECT m.grant_body,d.proposal_sha256,b.base_ref,b.base_sha,b.base_tree,b.pinned_at
            FROM missions m JOIN mission_dispatch d ON d.mission_id=m.mission_id
            JOIN mission_base b ON b.mission_id=m.mission_id AND b.work_id=d.work_id
            WHERE m.mission_id=? AND d.work_id=?""",(mid,b.work_id)).fetchone()
        if not original or g.source_sha256!=manifest_digest(dict(mission=decode(original[0]),
                work_id=b.work_id,proposal_sha256=original[1],base_ref=original[2],
                base_sha=original[3],base_tree=original[4],pinned_at=original[5])):
            return None
        lp=db.execute("SELECT binding_sha256,state,used,result FROM mission_gateway_loops WHERE mission_id=?",(mid,)).fetchone()
        if not lp or lp[:2]!=(g.digest(),"closed") or not lp[3]:
            return None
        loop=decode(lp[3])
        if type(lp[2]) is not int or not 1<=lp[2]<=10 or loop.get("proposals")!=lp[2]:
            return None
        ops=[]
        for rid,ordinal,op,state,result,repo_id,branch in db.execute("""SELECT request_id,ordinal,operation,state,result,
                repository_id,branch FROM gateway_operations WHERE authority_id=? ORDER BY ordinal""",(mid,)):
            if repo_id!=g.repository_id or branch!=g.branch or not result:
                return None
            ops.append(dict(request_id=rid,ordinal=ordinal,operation=op,state=state,result=decode(result)))
        return checkpoint(m,b,loop,ops)
    except (sqlite3.Error,ValueError,TypeError,KeyError,IndexError,AttributeError,RecursionError):
        return None


def base_files(cp):
    """Only old blobs already bound by the complete delta and read receipts."""
    return [dict(path=c["path"],git_blob_sha=c["before_blob"])
            for c in cp["changed_paths"] if c["change"]=="modified"]


def valid_base_source(cp,source,final_bytes):
    try:
        expected=base_files(cp)
        if (type(source) is not dict or set(source)!={"base_sha","files","total_bytes"}
                or source["base_sha"]!=cp["source_request"]["parent_sha"]
                or type(source["files"]) is not list or len(source["files"])!=len(expected)
                or type(source["total_bytes"]) is not int):
            return False
        total=0
        for item,f in zip(expected,source["files"]):
            raw=f["content"].encode("utf-8")
            if f!=text_record(item["path"],item["git_blob_sha"],raw):
                return False
            total+=len(raw)
        return total==source["total_bytes"] and total+final_bytes<=MAX_TOTAL_BYTES
    except (ValueError,TypeError,KeyError,AttributeError,UnicodeError,RecursionError):
        return False


def observe_base(cp,final_bytes,*,permitted,audit=None):
    """Read exact immutable old blobs, never arbitrary paths or refs.

    The checkpoint's complete base/head delta and original Gateway read
    receipts already bind each old blob to its path and pinned parent.
    Rehash returned bytes. No additional authority or test execution.
    """
    files=[]
    total=0
    cache={}
    for item in base_files(cp):
        if not permitted():
            return None,"grant_or_checkpoint_changed"
        blob=item["git_blob_sha"]
        try:
            if blob not in cache:
                kwargs=dict(permitted=permitted)
                if audit is not None:
                    kwargs["audit"]=audit
                cache[blob]=read_blob(cp["source_request"]["repository"],blob,**kwargs)
            raw=cache[blob]
            f=text_record(item["path"],blob,raw)
        except BlobReadError as exc:
            return None,exc.reason
        except (ValueError,TypeError,UnicodeError):
            return None,"blob_invalid"
        total+=f["size"]
        if total+final_bytes>MAX_TOTAL_BYTES:
            return None,"size_limit"
        files.append(f)
    if not permitted():
        return None,"grant_or_checkpoint_changed"
    return dict(base_sha=cp["source_request"]["parent_sha"],files=files,total_bytes=total),""


def valid_observation(cp,obs):
    """Revalidate exact source bytes and the complete checkpoint identity."""
    try:
        if (cp["schema"]!=SCHEMA or cp["execution_authorized"] is not False
                or cp["semantic_certification"] is not False
                or cp["checkpoint_sha256"]!=digest({k:v for k,v in cp.items() if k!="checkpoint_sha256"})
                or not isinstance(obs,dict) or set(obs)-{"base_source"}!={"checkpoint_sha256","source","ci",
                    "execution_authorized","semantic_certification"}
                or obs["checkpoint_sha256"]!=cp["checkpoint_sha256"]
                or obs["ci"]!=cp["ci"] or obs["execution_authorized"] is not False
                or obs["semantic_certification"] is not False):
            return False
        if not valid_source_observation(cp["source_request"],obs["source"]):
            return False
        # Legacy observed rows remain exactly reconstructible. The new Host
        # acquisition requests comparative evidence explicitly.
        if "base_source" not in obs:
            return True
        return (valid_base_source(cp,obs["base_source"],obs["source"]["total_bytes"])
                and len(json.dumps(obs,ensure_ascii=False).encode("utf-8"))<=MAX_STORED_BYTES)
    except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
        return False


def observe(cp,*,permitted,enabled=False,audit=None,comparative=False):
    """Host-only acquisition seam; caller owns durable claim and live checks.

    Never call directly with model-supplied checkpoint or permission callback.
    Existing source reader verifies final commit, parent, tree and Git blobs.
    No remote workflow launch, command execution, or repository writes.
    """
    if enabled is not True or not permitted():
        return None,"remote_evidence_not_admitted"
    try:
        if (cp["schema"]!=SCHEMA or cp["execution_authorized"] is not False
                or cp["semantic_certification"] is not False
                or cp["checkpoint_sha256"]!=digest({k:v for k,v in cp.items() if k!="checkpoint_sha256"})):
            return None,"remote_evidence_checkpoint_invalid"
        o,reason=observe_source(cp["source_request"],permitted=permitted,audit=audit)
        if o is None:
            return None,reason
        obs=dict(checkpoint_sha256=cp["checkpoint_sha256"],source=o,ci=cp["ci"],
                 execution_authorized=False,semantic_certification=False)
        if comparative is True:
            if not valid_source_observation(cp["source_request"],o):
                return None,"remote_evidence_unconfirmed"
            old,reason=observe_base(cp,o["total_bytes"],permitted=permitted,audit=audit)
            if old is None:
                return None,reason
            obs["base_source"]=old
        if not permitted() or not valid_observation(cp,obs):
            return None,"remote_evidence_unconfirmed"
        return obs,""
    except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
        return None,"remote_evidence_checkpoint_invalid"
