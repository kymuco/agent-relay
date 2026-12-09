"""Bounded natural contribution-result references and independently observed CI.

A peer-authored issue is a claim, not proof of branch ownership, semantic
completion, permission to merge, or complete CI coverage.
"""
import re
from github_ci import ci_record
from collaboration_protocol import REPO_RE, SHA_RE, matches
from capability_gateway import BRANCH


def agreement_url(repo, kind, number):
    if (not matches(repo, REPO_RE) or kind not in ("issue","pr")
            or type(number) is not int or not 0 < number < (1 << 63)):
        raise ValueError("invalid_result_surface")
    return f"https://github.com/{repo}/{'issues' if kind=='issue' else 'pull'}/{number}"


def result_links(repo, text, original_url):
    """Accept a single exact branch and SHA in ordinary whitespace-delimited prose."""
    if not matches(repo, REPO_RE) or type(text) is not str or len(text)>2000:
        return None
    tokens=set(text.split())
    if original_url not in tokens:
        return None
    prefix=f"https://github.com/{repo}/"
    branches={t[len(prefix+"tree/"):] for t in tokens if t.startswith(prefix+"tree/")}
    commits={t[len(prefix+"commit/"):] for t in tokens if t.startswith(prefix+"commit/")}
    if len(branches)!=1 or len(commits)!=1:
        return None
    branch,sha=next(iter(branches)),next(iter(commits))
    if not matches(branch,BRANCH) or not matches(sha,SHA_RE):
        return None
    return dict(branch=branch,commit_sha=sha)


def verified_result(repo, branch, sha, ci):
    if not (matches(repo,REPO_RE) and matches(branch,BRANCH) and matches(sha,SHA_RE)):
        return None
    evidence=ci_record(ci,sha)
    if evidence is None or evidence["status"]!="passed":
        return None
    return dict(repository=repo,branch=branch,commit_sha=sha,ci=evidence)


def local_result(reservation,snapshot):
    """Only a completed, unamended, exact Host-verified contribution with CI."""
    if type(snapshot) is not dict:
        return None
    a,b=reservation["assessment"],reservation["binding"]
    result=snapshot.get("result") or {}
    if (snapshot.get("status")!="completed" or snapshot.get("id")!=b["work_id"]
            or snapshot.get("pending_count")!=0 or result.get("pending_amendments")!=0
            or result.get("remote_verified") is not True or result.get("developer_status")!="ready"
            or result.get("repository","").casefold()!=a["repository"]
            or result.get("branch")!=b["branch"]):
        return None
    return verified_result(a["repository"],b["branch"],result.get("commit_sha"),result.get("ci"))
