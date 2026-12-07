"""SEC-02b1: read-only GitHub preflight for the Host-owned capability gateway.

Fixed GraphQL queries; no mutation methods, shell, redirects or model-owned
credentials. Observations are not dispatch tickets. The later durable gate
must revalidate live authority and use an atomic remote write precondition.
"""
from base64 import b64decode
from dataclasses import dataclass, replace
import hashlib
from urllib.request import Request as HttpRequest, build_opener

from collaboration_protocol import decode, encode, matches, SHA_RE
from collaboration_transport import NoRedirect
from capability_gateway import Grant, Facts, evaluate, parse_request, MAX_FILE_BYTES

API = "https://api.github.com/graphql"
MAX_RESPONSE = 4 * 1024 * 1024
MAX_TREE_ENTRIES = 8192
MAX_TREE_READS = 64
REGULAR = 0o100644
DIRECTORY = 0o40000
MODES = (REGULAR, 0o100755, DIRECTORY, 0o120000, 0o160000)
SCOPE = """query GatewayScope($owner:String!,$name:String!,$branch:String!,$base:GitObjectID!) {
 repository(owner:$owner,name:$name) {
  id databaseId nameWithOwner defaultBranchRef { name }
  ref(qualifiedName:$branch) { id name prefix target { __typename oid ... on Commit { tree { oid } } } }
  base:object(oid:$base) { __typename oid ... on Commit { tree { oid } } }
 }
}"""
COMPLETION_SCOPE = """query GatewayCompletionScope($owner:String!,$name:String!,$branch:String!,$base:GitObjectID!,$baseRef:String!) {
 repository(owner:$owner,name:$name) {
  id databaseId nameWithOwner defaultBranchRef { name }
  ref(qualifiedName:$branch) { id name prefix target { __typename oid ... on Commit { tree { oid } } } }
  base:object(oid:$base) { __typename oid ... on Commit { tree { oid } } }
  pinnedRef:ref(qualifiedName:$baseRef) { id name prefix target { __typename oid ... on Commit { tree { oid } } } }
 }
}"""
TREE = """query GatewayTree($repo:ID!,$oid:GitObjectID!) {
 node(id:$repo) { ... on Repository { id databaseId nameWithOwner
  object(oid:$oid) { __typename oid ... on Tree { entries { nameRaw mode oid } } }
 } }
}"""
BLOB = """query GatewayBlob($repo:ID!,$oid:GitObjectID!) {
 node(id:$repo) { ... on Repository { id databaseId nameWithOwner
  object(oid:$oid) { __typename oid ... on Blob { byteSize isBinary isTruncated text } }
 } }
}"""


class ObservationRejected(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise ObservationRejected(code)


def oid(kind, data):
    header = kind.encode("ascii") + b" " + str(len(data)).encode("ascii") + b"\0"
    return hashlib.sha1(header + data, usedforsecurity=False).hexdigest()


def node_id(value):
    return isinstance(value,str) and 1<=len(value)<=256 and value.isascii() and all(
        32<ord(c)<127 for c in value)


@dataclass(frozen=True)
class FileFact:
    path: str
    blob_sha: str | None
    text: str | None = None


@dataclass(frozen=True)
class Preflight:
    request_sha256: str
    repository_node_id: str
    ref_node_id: str | None
    head_sha: str | None
    files: tuple[FileFact,...]
    execution_authorized: bool = False
    expected_tree_sha: str | None = None


def tree_oid(rows):
    """Canonical Git tree ordering, preserving all untouched sibling modes."""
    rows=sorted(rows,key=lambda r:r[0].encode("utf-8")+(b"/" if r[1]==DIRECTORY else b""))
    raw=b"".join(format(mode,"o").encode("ascii")+b" "+name.encode("utf-8")+b"\0"+bytes.fromhex(sha)
        for name,mode,sha in rows)
    return oid("tree",raw)


def edited_tree(root,edits,lookup):
    """Predict the complete new tree from verified immutable trees and edits."""
    groups={}
    for path,text in edits:
        first,sep,rest=path.partition("/")
        groups.setdefault(first,[]).append((rest if sep else "",text))
    rows={name:(mode,sha) for name,mode,sha in (lookup(root) if root is not None else ())}
    for name,items in groups.items():
        if items[0][0]=="":
            require(len(items)==1,"edit_overlap")
            rows[name]=(REGULAR,oid("blob",items[0][1].encode("utf-8")))
        else:
            existing=rows.get(name)
            require(existing is None or existing[0]==DIRECTORY,"non_directory_ancestor")
            rows[name]=(DIRECTORY,edited_tree(existing[1] if existing else None,items,lookup))
    return tree_oid((name,mode,sha) for name,(mode,sha) in rows.items())


def checked_entries(obj, expected):
    """Reconstruct Git tree identity so partial entries cannot prove absence."""
    require(isinstance(obj,dict) and obj.get("__typename")=="Tree"
        and obj.get("oid")==expected, "tree_identity")
    entries=obj.get("entries")
    require(isinstance(entries,list) and len(entries)<=MAX_TREE_ENTRIES,"tree_size")
    rows=[]
    names=set()
    for entry in entries:
        require(isinstance(entry,dict) and type(entry.get("mode")) is int
            and entry["mode"] in MODES and matches(entry.get("oid"),SHA_RE)
            and isinstance(entry.get("nameRaw"),str),"tree_entry")
        try:
            raw=b64decode(entry["nameRaw"],validate=True)
            name=raw.decode("utf-8")
        except (ValueError,UnicodeError) as exc:
            raise ObservationRejected("tree_name") from exc
        require(bool(raw) and b"/" not in raw and b"\0" not in raw and raw not in (b".",b"..")
            and raw not in names,"tree_name")
        names.add(raw)
        rows.append((raw,name,entry["mode"],entry["oid"]))
    rows.sort(key=lambda r:r[0]+(b"/" if r[2]==DIRECTORY else b""))
    body=b"".join(format(mode,"o").encode("ascii")+b" "+raw+b"\0"+bytes.fromhex(sha)
        for raw,_,mode,sha in rows)
    require(oid("tree",body)==expected,"tree_incomplete_or_changed")
    return tuple((name,mode,sha) for _,name,mode,sha in rows)


class GitHubReadAdapter:
    def __init__(self, token, *, opener=None):
        require(isinstance(token,str) and 20<=len(token)<=512 and token.isascii()
            and all(32<ord(c)<127 for c in token),"credential_invalid")
        self._token=token
        self._opener=opener if opener is not None else build_opener(NoRedirect())

    def _query(self, query, variables):
        require(query in (SCOPE,TREE,BLOB,COMPLETION_SCOPE),"query_denied")
        request=HttpRequest(API,data=encode(dict(query=query,variables=variables)),headers={
            "Authorization":"Bearer "+self._token,"Content-Type":"application/json",
            "Accept":"application/json","User-Agent":"AgentRelay-Gateway"})
        try:
            with self._opener.open(request,timeout=15) as response:
                raw=response.read(MAX_RESPONSE+1)
            require(len(raw)<=MAX_RESPONSE,"response_size")
            payload=decode(raw)
        except ObservationRejected:
            raise
        except (OSError,ValueError,TypeError,UnicodeError) as exc:
            raise ObservationRejected("github_read_failed") from None
        require(isinstance(payload,dict) and not payload.get("errors")
            and isinstance(payload.get("data"),dict),"github_read_unconfirmed")
        return payload["data"]

    @staticmethod
    def _repository(repo, grant, expected_node=None):
        require(isinstance(repo,dict) and type(repo.get("databaseId")) is int
            and repo["databaseId"]==grant.repository_id
            and isinstance(repo.get("nameWithOwner"),str)
            and repo["nameWithOwner"].lower()==grant.repository and node_id(repo.get("id"))
            and (expected_node is None or repo["id"]==expected_node),"repository_identity")
        return repo

    @staticmethod
    def _commit(value, expected=None):
        require(isinstance(value,dict) and value.get("__typename")=="Commit"
            and matches(value.get("oid"),SHA_RE)
            and (expected is None or value["oid"]==expected)
            and isinstance(value.get("tree"),dict) and matches(value["tree"].get("oid"),SHA_RE),
            "commit_identity")
        return value["oid"],value["tree"]["oid"]

    def project_root(self,repository,repository_id,base,base_tree,*,permitted):
        """Read the exact declared root ref and commit, not a grant.

        Reuse the fixed read-only query; no arbitrary ref or mutation.
        This observes a root at query time, not an atomic remote ref lock.
        """
        from capability_gateway import REPOSITORY,integer
        from collaboration_protocol import valid_base
        try:
            require(matches(repository,REPOSITORY) and integer(repository_id,1,2**63-1)
                and valid_base(base) and matches(base_tree,SHA_RE)
                and not base["ref"].casefold().startswith("refs/heads/agentrelay/"),"project_root_contract")
            owner,name=repository.split("/")
            require(permitted() is True,"authority_changed")
            data=self._query(SCOPE,dict(owner=owner,name=name,branch=base["ref"],base=base["sha"]))
            require(permitted() is True,"authority_changed")
            repo=data.get("repository")
            require(isinstance(repo,dict) and type(repo.get("databaseId")) is int
                and repo["databaseId"]==repository_id and isinstance(repo.get("nameWithOwner"),str)
                and repo["nameWithOwner"].lower()==repository and node_id(repo.get("id")),
                "repository_identity")
            _,tree=self._commit(repo.get("base"),base["sha"])
            require(tree==base_tree,"base_tree_identity")
            root=repo.get("ref")
            require(isinstance(root,dict) and node_id(root.get("id"))
                and root.get("prefix")=="refs/heads/"
                and root.get("name")==base["ref"][len("refs/heads/"):],"base_ref_identity")
            _,tree=self._commit(root.get("target"),base["sha"])
            require(tree==base_tree,"base_ref_tree_identity")
            return dict(repository=repository,repository_id=repository_id,
                repository_node_id=repo["id"],ref_node_id=root["id"],base=dict(base),
                base_tree=tree,root_observed=True,execution_authorized=False)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
            return None

    def completion_head(self,identity,*,permitted):
        """One read-only query for a Host-derived remote completion identity.

        No proposal parser, mutation ticket, fallback or new execution grant.
        The caller owns the live completion claim and its revalidation.
        """
        try:
            b=identity["remote_goal"]
            owner,name=identity["repository"].split("/")
            branch=identity["branch"]
            require(permitted() is True,"authority_changed")
            variables=dict(owner=owner,name=name,branch="refs/heads/"+branch,base=b["base_sha"])
            base_ref=b.get("base_ref")
            if base_ref is not None:
                require(isinstance(base_ref,str) and base_ref.startswith("refs/heads/")
                    and base_ref!=variables["branch"],"base_ref_identity")
                variables["baseRef"]=base_ref
            data=self._query(COMPLETION_SCOPE if base_ref is not None else SCOPE,variables)
            require(permitted() is True,"authority_changed")
            repo=data.get("repository")
            require(isinstance(repo,dict) and type(repo.get("databaseId")) is int
                and repo["databaseId"]==b["repository_id"]
                and isinstance(repo.get("nameWithOwner"),str)
                and repo["nameWithOwner"].lower()==identity["repository"]
                and node_id(repo.get("id")),"repository_identity")
            default=repo.get("defaultBranchRef")
            require(isinstance(default,dict) and isinstance(default.get("name"),str)
                and default["name"] and default["name"]!=branch,"default_branch_denied")
            base,tree=self._commit(repo.get("base"),b["base_sha"])
            require(tree==b["base_tree"],"base_tree_identity")
            if base_ref is not None:
                pinned=repo.get("pinnedRef")
                require(isinstance(pinned,dict) and pinned.get("prefix")=="refs/heads/"
                    and pinned.get("name")==base_ref[len("refs/heads/"):]
                    and node_id(pinned.get("id")),"base_ref_identity")
                _,pinned_tree=self._commit(pinned.get("target"),b["base_sha"])
                require(pinned_tree==b["base_tree"],"base_ref_tree_identity")
            ref=repo.get("ref")
            require(isinstance(ref,dict) and ref.get("name")==branch
                and ref.get("prefix")=="refs/heads/" and node_id(ref.get("id")),"branch_identity")
            head,tree=self._commit(ref.get("target"))
            if head!=identity["head_sha"]:
                return head
            require(tree==b["head_tree"],"head_tree_identity")
            return head
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
            return None

    def preflight(self,grant,raw,local_facts,*,permitted):
        """Host supplies live local facts/callback; overwrite remote observations."""
        require(type(grant) is Grant and grant.valid() and type(local_facts) is Facts,
            "local_authority_invalid")
        req=parse_request(raw)
        # A hypothetical remote state is used ONLY as a local rejection filter.
        # It cannot authorize I/O or be returned as an observation.
        probe=replace(local_facts,repository_id=grant.repository_id,branch_observed=True,
            head_sha=None if req.operation=="create_branch" else req.expected_sha)
        require(evaluate(grant,raw,probe).outcome=="allow_preview","local_scope_denied")

        def query(q,variables):
            require(permitted() is True,"authority_changed")
            value=self._query(q,variables)
            require(permitted() is True,"authority_changed")
            return value

        owner,name=grant.repository.split("/")
        data=query(SCOPE,dict(owner=owner,name=name,branch="refs/heads/"+grant.branch,base=grant.base_sha))
        repo=self._repository(data.get("repository"),grant)
        rid=repo["id"]
        default=repo.get("defaultBranchRef")
        require(isinstance(default,dict) and isinstance(default.get("name"),str)
            and default["name"] and default["name"]!=grant.branch,"default_branch_denied")
        require("ref" in repo,"branch_unobserved")
        base,base_tree=self._commit(repo.get("base"),grant.base_sha)
        ref=repo["ref"]
        head,head_tree,refid=None,None,None
        if ref is not None:
            require(isinstance(ref,dict) and ref.get("name")==grant.branch
                and ref.get("prefix")=="refs/heads/" and node_id(ref.get("id")),"branch_identity")
            head,head_tree=self._commit(ref.get("target"))
            refid=ref["id"]
        actual=replace(local_facts,repository_id=repo["databaseId"],branch_observed=True,head_sha=head)
        decision=evaluate(grant,raw,actual)
        require(decision.outcome=="allow_preview",decision.reason)
        cache={}

        def tree(sha):
            if sha not in cache:
                require(len(cache)<MAX_TREE_READS,"tree_read_budget")
                data=query(TREE,dict(repo=rid,oid=sha))
                obj=self._repository(data.get("node"),grant,rid).get("object")
                cache[sha]=checked_entries(obj,sha)
            return cache[sha]

        def lookup(root,path):
            parts=path.split("/")
            for i,part in enumerate(parts):
                rows=tree(root)
                same=[r for r in rows if r[0].casefold().rstrip(". ")==part.casefold()]
                if not same:
                    return None
                require(len(same)==1 and same[0][0]==part,"path_alias")
                _,mode,sha=same[0]
                if i==len(parts)-1:
                    require(mode==REGULAR,"nonregular_file")
                    return sha
                require(mode==DIRECTORY,"non_directory_ancestor")
                root=sha
            raise ObservationRejected("path_invalid")

        files=[]
        expected_tree=None
        if req.operation=="commit_files":
            for edit in req.edits:
                sha=lookup(head_tree,edit.path)
                require(sha==edit.expected_blob,"blob_precondition")
                files.append(FileFact(edit.path,sha))
            expected_tree=edited_tree(head_tree,[(e.path,e.text) for e in req.edits],tree)
            require(expected_tree!=head_tree,"no_tree_change")
        elif req.operation=="read_file":
            root=base_tree if req.expected_sha==base else head_tree
            sha=lookup(root,req.path)
            require(sha is not None,"file_absent")
            data=query(BLOB,dict(repo=rid,oid=sha))
            obj=self._repository(data.get("node"),grant,rid).get("object")
            require(isinstance(obj,dict) and obj.get("__typename")=="Blob" and obj.get("oid")==sha
                and obj.get("isBinary") is False and obj.get("isTruncated") is False
                and isinstance(obj.get("text"),str),"blob_not_text")
            raw_text=obj["text"].encode("utf-8")
            require(len(raw_text)<=MAX_FILE_BYTES and type(obj.get("byteSize")) is int
                and obj["byteSize"]==len(raw_text) and oid("blob",raw_text)==sha,"blob_identity")
            files.append(FileFact(req.path,sha,obj["text"]))
        require(permitted() is True,"authority_changed")
        if req.operation=="create_branch":
            expected_tree=base_tree
        return Preflight(decision.request_sha256,rid,refid,head,tuple(files),
            expected_tree_sha=expected_tree)
