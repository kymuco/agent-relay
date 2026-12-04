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


def project(m,origin):
    """Produce a redacted projection only from current, validated native bundles."""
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
