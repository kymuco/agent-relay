"""Exact-candidate collective decisions; observed assent is never merge authority."""
from hashlib import sha256
import re
from collaboration_protocol import encode, matches, SHA_RE, REPO_RE
from capability_gateway import BRANCH
from factory_result_exchange import agreement_url

LABELS={"accept":"I accept this integration candidate.",
        "revise":"I request changes to this integration candidate.",
        "abstain":"I cannot assess this integration candidate."}


def looks_like_candidate(repo,body):
    """Reserve only the ordinary integration-announcement shape for dedicated review."""
    if not matches(repo,REPO_RE) or type(body) is not str or len(body)>2000:
        return False
    prefix=f"https://github.com/{repo}/"
    tokens=set(body.split())
    branches={t[len(prefix+"tree/"):] for t in tokens if t.startswith(prefix+"tree/")}
    commits={t[len(prefix+"commit/"):] for t in tokens if t.startswith(prefix+"commit/")}
    return (len(branches)==1 and all(matches(b,BRANCH) for b in branches)
        and len(commits) in (3,4) and all(matches(s,SHA_RE) for s in commits)
        and any(re.fullmatch(re.escape(prefix)+r"(?:issues|pull)/[1-9][0-9]{0,18}",t)
                for t in tokens))


def candidate_links(grant,review,body):
    """Natural announcement with one branch, candidate SHA and both input SHAs."""
    if type(body) is not str or len(body)>2000:
        return None
    repo=grant.repository.casefold()
    pair=review["pair"]
    reservation=pair["local"]["reservation"]
    a=reservation["assessment"]
    if agreement_url(repo,reservation["kind"],a["number"]) not in body.split():
        return None
    prefix=f"https://github.com/{repo}/"
    tokens=set(body.split())
    branches={t[len(prefix+"tree/"):] for t in tokens if t.startswith(prefix+"tree/")}
    commits={t[len(prefix+"commit/"):] for t in tokens if t.startswith(prefix+"commit/")}
    local,peer=review["local"]["commit_sha"],review["peer"]["commit_sha"]
    parents=[local,peer] if grant.account_id<grant.peer_account_id else [peer,local]
    if (len(branches)!=1 or len(commits)!=3 or not set(parents)<=commits
            or not all(matches(s,SHA_RE) for s in commits) or len(set(parents))!=2):
        return None
    branch=next(iter(branches))
    sha=next(iter(commits-set(parents)))
    low,high=sorted((grant.account_id,grant.peer_account_id))
    pair_id=sha256(encode(dict(repository_id=grant.repository_id,
        surface_id=a["surface_id"],parents=parents,account_id=low,peer_account_id=high))).hexdigest()
    if not matches(branch,BRANCH) or branch.split("/")[-1]!=pair_id[:32]:
        return None
    return dict(branch=branch,commit_sha=sha,parents=parents)


def assessment(value):
    if (type(value) is not dict or set(value)!={"verdict","reason"}
            or type(value["verdict"]) is not str or value["verdict"] not in LABELS
            or type(value["reason"]) is not str):
        return None
    reason=value["reason"]
    if (not 1<=len(reason.strip())<=800 or reason!=reason.strip()
            or any(ord(c)<32 for c in reason)
            or any(x in reason for x in ("https://","http://","<!--","@"))):
        return None
    return dict(value)


def ballot_body(repo,sha,value):
    if not matches(repo,REPO_RE) or not matches(sha,SHA_RE) or assessment(value) is None:
        raise ValueError("invalid_collective_ballot")
    return LABELS[value["verdict"]]+f"\nhttps://github.com/{repo}/commit/{sha}\n"+value["reason"]


def parse_ballot(repo,sha,text):
    if type(text) is not str:
        return None
    lines=text.split("\n")
    if len(lines)!=3 or lines[1]!=f"https://github.com/{repo}/commit/{sha}":
        return None
    verdict=next((k for k,v in LABELS.items() if v==lines[0]),None)
    return assessment(dict(verdict=verdict,reason=lines[2])) if verdict is not None else None


def decision(local_account,peer_account,ballots,local_assessment):
    """One current, unambiguous ballot from each actor; no unilateral approval."""
    if any(x.get("verdict")=="revise" for x in ballots.values()):
        return "changes_requested"
    own=ballots.get(local_account)
    peer=ballots.get(peer_account)
    if own is None or peer is None or own!=local_assessment:
        return "awaiting_votes"
    if own["verdict"]==peer["verdict"]=="accept":
        return "accepted_observed"
    return "assessment_incomplete"
