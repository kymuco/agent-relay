"""NA-08.14.3c2a: minimal shared evidence descriptor and independent delta.

No owner/chat IDs, private records, source text, logs or test names on the
wire. A reported parent is not a trusted originally authorized base.
"""
from collaboration_protocol import matches,SHA_RE,DIGEST_RE,manifest_digest
from collaboration_tasks import valid_paths

SCHEMA="agentrelay.dynamic-result-evidence.v1"
KEYS=set("schema parent_sha parent_tree head_tree changed_paths delta_sha256 scope_observation_sha256 test_observation_sha256".split())


def valid_descriptor(d,head):
    return (isinstance(d,dict) and set(d)==KEYS and d["schema"]==SCHEMA
            and matches(head,SHA_RE) and matches(d["parent_sha"],SHA_RE)
            and d["parent_sha"]!=head and matches(d["parent_tree"],SHA_RE)
            and matches(d["head_tree"],SHA_RE) and d["parent_tree"]!=d["head_tree"]
            and valid_paths(d["changed_paths"],4) and d["changed_paths"]==sorted(d["changed_paths"])
            and matches(d["delta_sha256"],DIGEST_RE)
            and matches(d["scope_observation_sha256"],DIGEST_RE)
            and (d["test_observation_sha256"] is None or matches(d["test_observation_sha256"],DIGEST_RE)))


def rows(before,after):
    return [dict(path=p,before=before.get(p),after=after.get(p),
                 change="added" if p not in before else "removed" if p not in after else "modified")
            for p in sorted(before.keys()|after.keys()) if before.get(p)!=after.get(p)]


def regular(entry):
    return entry is None or (isinstance(entry,list) and len(entry)==3
            and entry[0]=="blob" and entry[1] in ("100644","100755") and matches(entry[2],SHA_RE))


def remote_scope_descriptor(changes,parent,parent_tree,head_tree,head,snapshot_sha256,allowed):
    """Same wire schema as native scope evidence; no test bundle is asserted.

    The caller supplies a validated complete path delta, not sampled file
    names. For the remote lane the scope digest identifies the exact
    project-snapshot observation admitted at completion.
    """
    try:
        if (not isinstance(changes,list) or not changes or not valid_paths(allowed,4)):
            return None
        delta=[]
        for c in changes:
            if (not isinstance(c,dict) or set(c)!={"path","change","before_blob","git_blob_sha"}
                    or c["path"] not in allowed or not matches(c["git_blob_sha"],SHA_RE)):
                return None
            old=c["before_blob"]
            new=c["git_blob_sha"]
            if (c["change"] not in ("added","modified")
                    or (c["change"]=="added" and old is not None)
                    or (c["change"]=="modified" and (not matches(old,SHA_RE) or old==new))):
                return None
            delta.append(dict(path=c["path"],change=c["change"],
                before=["blob","100644",old] if old is not None else None,
                after=["blob","100644",new]))
        d=dict(schema=SCHEMA,parent_sha=parent,parent_tree=parent_tree,head_tree=head_tree,
            changed_paths=[r["path"] for r in delta],delta_sha256=manifest_digest(delta),
            scope_observation_sha256=snapshot_sha256,test_observation_sha256=None)
        return d if valid_descriptor(d,head) else None
    except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
        return None


def project_remote(m,origin):
    """Recheck a remote completion's redacted scope against Host history.

    Neither the remote assessment nor its completion digest is independent
    proof. Peer source/CI verification still uses the existing chain gate.
    This projection performs no I/O and never exports source text.
    """
    from mission_continuation import digest
    from mission_remote_evidence import changed_paths
    from mission_snapshot import candidate
    try:
        r=m["completion"]
        i=m["integration"]
        head=i["head_sha"]
        if (m["status"]!="completed" or m["shared_origin"]!=origin
                or m["max_tasks"]!=1 or m["used_tasks"]!=1
                or r["completion_kind"]!="host_admitted_remote_model_assessment"
                or r["completion_sha256"]!=digest({k:v for k,v in r.items() if k!="completion_sha256"})
                or r["mission_id"]!=m["mission_id"] or r["repository"]!=m["repository"]
                or r["branch"]!=m["integration_branch"] or r["head_sha"]!=head
                or r["original_goal"]!=m["goal"] or r["original_criteria"]!=m["criteria"]
                or any(r[k] is not False for k in ("semantic_certification","execution_authorized","merge_authorized"))):
            return None
        basis=r["remote_goal_basis"]
        adm=r["admission"]
        if (adm["identity"]["remote_goal"]!=basis or adm["observed_head"]!=head
                or adm["identity"]["head_sha"]!=head
                or any(adm["checks"].get(k)!="pass" for k in
                       ("formal_finish_authority","remote_head","checkpoint_recheck","remote_evidence_identity"))
                or basis["base_sha"]!=i["initial_base_sha"] or basis["base_tree"]!=i["base_tree"]
                or basis["assessment_sha256"]!=(m.get("remote_goal") or {}).get("evaluation_sha256")
                or basis["checkpoint_sha256"]!=(m.get("remote_evidence") or {}).get("checkpoint_sha256")
                or basis["observation_sha256"]!=(m.get("remote_evidence") or {}).get("observation_sha256")):
            return None
        cp=candidate({**m,"status":"active"})
        snapshots=m.get("project_snapshots",[])
        if (not cp or len(snapshots)!=1 or cp["task_no"]!=1
                or cp["commit_sha"]!=head or cp["parent_sha"]!=basis["base_sha"]
                or cp["base_sha"]!=basis["base_sha"] or cp["base_tree"]!=basis["base_tree"]
                or cp["commit_tree"]!=basis["head_tree"]):
            return None
        row=snapshots[0]
        o=row["observation"]
        if (row["state"]!="observed" or row["request"]!=cp
                or row["observation_sha256"]!=digest(o)
                or o["head_state"]!="matched_at_both_reads"
                or o["head_before"]!=head or o["head_after"]!=head):
            return None
        if "base" in origin and (origin["base"]["sha"]!=basis["base_sha"]
                or origin["dynamic"]["base_tree"]!=basis["base_tree"]):
            return None
        changes=changed_paths(o["comparison"],origin["paths"])
        d=remote_scope_descriptor(changes,basis["base_sha"],basis["base_tree"],
            basis["head_tree"],head,row["observation_sha256"],origin["paths"])
        return d if d is not None and d==basis["scope_descriptor"] else None
    except (ValueError,TypeError,KeyError,AttributeError,IndexError,RecursionError):
        return None


def project(m,origin):
    """Produce a redacted projection only from current, validated native bundles."""
    if (m.get("completion") or {}).get("completion_kind")=="host_admitted_remote_model_assessment":
        return project_remote(m,origin)
    from mission_scope_evidence import current_bundle as scope_bundle
    from mission_test_evidence import current_bundle as test_bundle
    from mission_regression import candidates
    try:
        i=m["integration"]
        head=i["head_sha"]
        if (m["status"]!="completed" or m["shared_origin"]!=origin
                or m["max_tasks"]!=1 or m["used_tasks"]!=1):
            return None
        cp=candidates({**m,"status":"active"})
        scope=scope_bundle(m)
        if len(cp)!=1 or not scope:
            return None
        c=cp[0]
        o=scope["observation"]
        if (len(o["commits"])!=1 or c["commit_sha"]!=head
                or c["parent_sha"]!=i["initial_base_sha"] or c["parent_tree"]!=i["base_tree"]
                or o["commits"][0]["parent_sha"]!=c["parent_sha"]
                or o["commits"][0]["commit_sha"]!=head):
            return None
        changes=o["commits"][0]["changes"]
        paths=[r["path"] for r in changes]
        if (not paths or paths!=o["changed_paths"] or not set(paths)<=set(origin["paths"])
                or not all(regular(r["before"]) and regular(r["after"]) for r in changes)):
            return None
        test=test_bundle(m)
        test_digest=None
        if test and test["request"]["commit_sha"]==head:
            test_digest=test["observation_sha256"]
        d=dict(schema=SCHEMA,parent_sha=c["parent_sha"],parent_tree=c["parent_tree"],
               head_tree=c["commit_tree"],changed_paths=paths,delta_sha256=manifest_digest(changes),
               scope_observation_sha256=scope["observation_sha256"],test_observation_sha256=test_digest)
        return d if valid_descriptor(d,head) else None
    except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
        return None


def inspect_delta(git,claim,tree_sha,parents,entries):
    """Independent complete leaf diff, relative to the declared direct parent.

    Return negative observations as data, not a positive scope certification.
    Inaccessible or malformed objects raise; the caller fails closed.
    """
    d=claim["report"].get("evidence")
    if d is None:
        return None
    head=claim["report"]["head_sha"]
    if not valid_descriptor(d,head):
        return dict(state="invalid_descriptor",scope_verified=False)
    if parents!=[d["parent_sha"]] or tree_sha!=d["head_tree"]:
        return dict(state="lineage_mismatch",scope_verified=False)
    parent_tree,_=git.commit(d["parent_sha"])
    if parent_tree!=d["parent_tree"]:
        return dict(state="parent_tree_mismatch",scope_verified=False)
    original=git.tree(parent_tree)
    changes=rows(original,entries)
    paths=[r["path"] for r in changes]
    outside=[p for p in paths if p not in claim["offer"]["paths"]]
    # Bound output independently from the size of the remote tree.
    if outside or not changes or not all(regular(r["before"]) and regular(r["after"]) for r in changes):
        return dict(state="scope_violation",scope_verified=False,changed_count=len(paths),
                    outside_count=len(outside),outside_sample=outside[:8])
    if paths!=d["changed_paths"] or manifest_digest(changes)!=d["delta_sha256"]:
        return dict(state="delta_mismatch",scope_verified=False,changed_count=len(paths))
    return dict(state="matched_declared_parent",scope_verified=True,parent_sha=d["parent_sha"],
                parent_tree=parent_tree,head_tree=tree_sha,changed_paths=paths,
                delta_sha256=manifest_digest(changes),
                test_observation_sha256=d["test_observation_sha256"],
                test_observation_verified=False,original_base_authority_verified=False)
