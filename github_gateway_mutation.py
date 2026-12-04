"""SEC-02b2: one-shot Host-controlled GitHub mutation transport.

Not integrated into the mission runtime. The caller must provide a trusted
durable begin_submission callback (SEC-02c); no default authority, retries,
force updates, model-selected queries, or fallback connector. A mutation
response is an observation, not semantic verification or proof of current
remote head. Once submission begins every ambiguous outcome stays uncertain.
"""
from base64 import b64encode
from dataclasses import dataclass
from urllib.request import Request as HttpRequest

from capability_gateway import parse_request
from collaboration_protocol import decode,encode,manifest_digest,matches,SHA_RE
from github_gateway_read import (
    API,MAX_RESPONSE,GitHubReadAdapter,ObservationRejected,node_id,require,
)

CREATE = """mutation GatewayCreate($input:CreateRefInput!) {
 createRef(input:$input) { clientMutationId ref { id name prefix
 repository { id databaseId nameWithOwner }
 target { __typename oid ... on Commit { tree { oid } } } } }
}"""
COMMIT = """mutation GatewayCommit($input:CreateCommitOnBranchInput!) {
 createCommitOnBranch(input:$input) { clientMutationId
 commit { oid tree { oid } parents(first:2) { totalCount nodes { oid } }
 repository { id databaseId nameWithOwner } messageHeadline }
 ref { id name prefix repository { id databaseId nameWithOwner }
 target { __typename oid ... on Commit { tree { oid } } } } }
}"""


@dataclass(frozen=True)
class Submission:
    authority_sha256: str
    request_id: str
    request_sha256: str
    operation: str
    repository_node_id: str
    ref_node_id: str | None
    expected_head: str | None
    expected_tree: str
    mutation_sha256: str


@dataclass(frozen=True)
class MutationResult:
    state: str
    submission: Submission
    reason: str
    commit_sha: str | None = None
    tree_sha: str | None = None
    ref_node_id: str | None = None
    authority_live_after: bool = False


class GitHubMutationAdapter(GitHubReadAdapter):
    def _mutate_once(self,query,variables):
        require(query in (CREATE,COMMIT),"mutation_denied")
        request=HttpRequest(API,data=encode(dict(query=query,variables=variables)),headers={
            "Authorization":"Bearer "+self._token,"Content-Type":"application/json",
            "Accept":"application/json","User-Agent":"AgentRelay-Gateway"})
        with self._opener.open(request,timeout=15) as response:
            raw=response.read(MAX_RESPONSE+1)
        require(len(raw)<=MAX_RESPONSE,"response_size")
        payload=decode(raw)
        require(isinstance(payload,dict) and not payload.get("errors")
            and isinstance(payload.get("data"),dict),"mutation_unconfirmed")
        return payload["data"]

    def execute(self,grant,raw,local_facts,*,permitted,begin_submission):
        """A trusted Host callback must durably consume this exact submission.

        The callback is a seam, NOT a journal implementation. A True result is
        a trusted assertion of durable one-shot admission. It must serialize
        with stop, recheck current grant and budget, and reject replay. No I/O
        inside that callback. Uncertain submissions must never be retried.
        """
        req=parse_request(raw)
        require(req.operation in ("create_branch","commit_files"),"not_mutation")
        require(callable(begin_submission) and callable(permitted),"host_gate_required")
        p=self.preflight(grant,raw,local_facts,permitted=permitted)
        require(matches(p.expected_tree_sha,SHA_RE),"expected_tree_missing")
        message="AgentRelay gateway "+req.request_id
        if req.operation=="create_branch":
            require(p.ref_node_id is None and p.head_sha is None,"branch_not_absent")
            query=CREATE
            inp=dict(repositoryId=p.repository_node_id,name="refs/heads/"+grant.branch,
                oid=grant.base_sha,clientMutationId=req.request_id)
        else:
            require(node_id(p.ref_node_id) and p.head_sha==req.expected_sha,"branch_precondition")
            query=COMMIT
            inp=dict(branch=dict(id=p.ref_node_id),expectedHeadOid=p.head_sha,
                message=dict(headline=message),clientMutationId=req.request_id,
                fileChanges=dict(additions=[dict(path=e.path,
                    contents=b64encode(e.text.encode("utf-8")).decode("ascii")) for e in req.edits]))
        variables=dict(input=inp)
        s=Submission(grant.digest(),req.request_id,p.request_sha256,req.operation,
            p.repository_node_id,p.ref_node_id,p.head_sha,p.expected_tree_sha,
            manifest_digest(dict(query=query,variables=variables)))
        require(permitted() is True,"authority_changed")
        if begin_submission(s) is not True:
            return MutationResult("not_submitted",s,"host_reservation_denied")
        # The callback already consumed the attempt. Stop in this gap must
        # not return a reusable ticket, even when no POST actually happened.
        if permitted() is not True:
            return MutationResult("not_submitted",s,"authority_changed")
        try:
            data=self._mutate_once(query,variables)
            payload=data.get("createRef" if query==CREATE else "createCommitOnBranch")
            require(isinstance(payload,dict) and payload.get("clientMutationId")==req.request_id,
                "mutation_identity")
            ref=payload.get("ref")
            require(isinstance(ref,dict) and ref.get("name")==grant.branch
                and ref.get("prefix")=="refs/heads/" and node_id(ref.get("id"))
                and (query==CREATE or ref["id"]==p.ref_node_id),"mutation_ref")
            self._repository(ref.get("repository"),grant,p.repository_node_id)
            sha,tree=self._commit(ref.get("target"))
            require(tree==p.expected_tree_sha,"mutation_tree")
            if query==CREATE:
                require(sha==grant.base_sha,"mutation_base")
            else:
                commit=payload.get("commit")
                require(isinstance(commit,dict) and commit.get("oid")==sha
                    and sha!=p.head_sha and commit.get("tree")=={"oid":tree}
                    and commit.get("messageHeadline")==message,"mutation_commit")
                self._repository(commit.get("repository"),grant,p.repository_node_id)
                require(commit.get("parents")=={"totalCount":1,"nodes":[{"oid":p.head_sha}]},
                    "mutation_parent")
            # Preserve an exact historical receipt even when stop happened
            # after POST. The caller must never use it as new authority.
            return MutationResult("observed",s,"matching_mutation_response",sha,tree,
                ref["id"],permitted() is True)
        except (OSError,ValueError,TypeError,KeyError,UnicodeError,RecursionError):
            # Do not expose remote error text, credentials, or proposal data.
            return MutationResult("uncertain",s,"mutation_unconfirmed")
