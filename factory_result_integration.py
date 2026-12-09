"""Host-checked isolated integration contract; not a connector sandbox."""
import hashlib
import re

from collaboration_protocol import encode, matches, SHA_RE
from capability_gateway import BRANCH
from github_ci import ci_record


def elected(grant):
    """Both profiles derive the same integrator from their pinned account IDs."""
    return grant.account_id < grant.peer_account_id


def integration_plan(review,grant,bot_id,generation):
    a=review["pair"]["local"]["reservation"]["assessment"]
    if (review.get("status")!="review_reported" or not elected(grant)
            or a["repository"]!=grant.repository.casefold()
            or a["repository_id"]!=grant.repository_id
            or a["agent"]!=grant.agent or a["peer"]!=grant.peer
            or review["pair"]["local"]["grant_sha256"]!=grant.digest
            or type(bot_id) is not int or bot_id<=0
            or type(generation) is not int or generation<0):
        return None
    parents=[review[k]["commit_sha"] for k in ("local","peer")]
    if len(set(parents))!=2 or not all(matches(s,SHA_RE) for s in parents):
        return None
    pair_id=hashlib.sha256(encode(dict(repository_id=grant.repository_id,
        surface_id=a["surface_id"],parents=parents,
        account_id=grant.account_id,peer_account_id=grant.peer_account_id))).hexdigest()
    branch=f"agentrelay/bot-{bot_id}/integration-{pair_id[:24]}"
    if not matches(branch,BRANCH):
        return None
    return dict(repository=grant.repository,repository_id=grant.repository_id,
        project=grant.project,surface_id=a["surface_id"],agent=grant.agent,peer=grant.peer,
        account_id=grant.account_id,peer_account_id=grant.peer_account_id,
        grant_sha256=grant.digest,review_sha256=hashlib.sha256(encode(review)).hexdigest(),
        generation=generation,bot_id=bot_id,parents=parents,branch=branch)


def lineage(plan,sha,identity):
    if (not matches(sha,SHA_RE) or sha in plan["parents"] or type(identity) is not dict
            or identity.get("sha")!=sha or not matches(identity.get("tree"),SHA_RE)
            or identity.get("parents")!=plan["parents"]):
        return None
    return dict(sha=sha,tree=identity["tree"],parents=list(plan["parents"]))


def integrated_ci(sha,ci):
    value=ci_record(ci,sha)
    return value if value is not None and value["status"]=="passed" else None
