"""One bounded collective repair round. Votes are evidence, never authority."""
from hashlib import sha256
from collaboration_protocol import encode, matches, SHA_RE
from capability_gateway import BRANCH
from factory_collective_decisions import assessment
from factory_result_exchange import agreement_url


def revision_basis(grant,context,item):
    """Both current, exact, non-abstaining votes; own vote bound to private assessment."""
    if (context.get("predecessor") is not None or context["discussion_blocked"]
            or not item or item["phase"]!="publication_reserved_unknown"
            or item["grant_sha256"]!=grant.digest
            or item["candidate"]!=context["candidate"] or item["review"]!=context["review"]):
        return None
    ballots=context["ballots"]
    ids={str(grant.account_id),str(grant.peer_account_id)}
    if set(ballots)!=ids:
        return None
    values=[assessment(v["assessment"]) for v in ballots.values()]
    if (any(v is None or v["verdict"]=="abstain" for v in values)
            or not any(v["verdict"]=="revise" for v in values)
            or ballots[str(grant.account_id)]["assessment"]!=item.get("assessment")):
        return None
    observation=item.get("last_observation") or {}
    if observation.get("status")!="changes_requested" or observation.get("ballots")!=ballots:
        return None
    c=context["candidate"]
    return dict(candidate=c,ballots=ballots)


def revision_suffix(grant,basis):
    a=basis["candidate"]
    return sha256(encode(dict(repository_id=grant.repository_id,
        previous_issue_id=a["remote_id"],previous_sha=a["commit_sha"],
        ballots=basis["ballots"],accounts=sorted((grant.account_id,grant.peer_account_id))))).hexdigest()[:32]


def revision_plan(grant,context,basis,bot_id,generation):
    if (grant.account_id>=grant.peer_account_id or type(bot_id) is not int or bot_id<=0
            or type(generation) is not int or generation<0):
        return None
    branch=f"agentrelay/bot-{bot_id}/{revision_suffix(grant,basis)}"
    if not matches(branch,BRANCH) or branch==basis["candidate"]["branch"]:
        return None
    return dict(repository=grant.repository,repository_id=grant.repository_id,
        project=grant.project,grant_sha256=grant.digest,generation=generation,
        branch=branch,parents=[basis["candidate"]["commit_sha"]],basis=basis)


def revision_links(grant,review,basis,body):
    """Natural handoff: original agreement, previous issue, 4 exact commit URLs."""
    if type(body) is not str or len(body)>2000:
        return None
    repo=grant.repository.casefold()
    reservation=review["pair"]["local"]["reservation"]
    a=reservation["assessment"]
    old=basis["candidate"]
    prefix=f"https://github.com/{repo}/"
    tokens=set(body.split())
    if (agreement_url(repo,reservation["kind"],a["number"]) not in tokens
            or f"{prefix}issues/{old['number']}" not in tokens):
        return None
    branches={t[len(prefix+"tree/"):] for t in tokens if t.startswith(prefix+"tree/")}
    commits={t[len(prefix+"commit/"):] for t in tokens if t.startswith(prefix+"commit/")}
    required={old["commit_sha"],*old["parents"]}
    if (len(branches)!=1 or len(required)!=3 or len(commits)!=4
            or not required<=commits or not all(matches(s,SHA_RE) for s in commits)):
        return None
    branch=next(iter(branches))
    if (not matches(branch,BRANCH) or branch==old["branch"]
            or branch.split("/")[-1]!=revision_suffix(grant,basis)):
        return None
    return dict(branch=branch,commit_sha=next(iter(commits-required)),
                parents=[old["commit_sha"]])
