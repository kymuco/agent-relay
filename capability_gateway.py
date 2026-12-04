"""SEC-02a: pure admission policy for a future Host-controlled GitHub adapter.

No network, credentials, model calls, reservations or executable tickets.
Only trusted Host state may construct a Grant and Facts. A model supplies
only a strict operation proposal; allow_preview is not permission to send.
"""
from dataclasses import asdict, dataclass
import re

from collaboration_protocol import decode, encode, manifest_digest, ID_RE, SHA_RE, DIGEST_RE, matches

SCHEMA = "github.gateway.request.v1"
GRANT_SCHEMA = "github.gateway.authority.v1"
OPERATIONS = ("read_file", "create_branch", "commit_files")
MAX_PATHS = 32
MAX_EDITS = 8
MAX_FILE_BYTES = 65536
MAX_REQUEST_BYTES = 262144
REPOSITORY = re.compile(r"[a-z0-9_.-]{1,100}/[a-z0-9_.-]{1,100}")
BRANCH = re.compile(r"agentrelay/bot-[0-9]+/(?:mission-)?[0-9a-f]{32}")
PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")
RESERVED = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", re.I)


def path_valid(path):
    if not isinstance(path,str) or len(path)>120 or not PATH.fullmatch(path):
        return False
    parts=path.split("/")
    if any(p in (".","..") or p.casefold()==".git" or p.endswith(".")
            or RESERVED.fullmatch(p) for p in parts):
        return False
    # First gateway slice excludes CI configuration, even in an allowlist.
    return not (parts[0].casefold()==".github" or parts[-1].casefold()==".gitmodules")


def paths_valid(paths):
    return (type(paths) is tuple and 1<=len(paths)<=MAX_PATHS
        and all(path_valid(p) for p in paths)
        and len({p.casefold() for p in paths})==len(paths)
        and not any(a.casefold().startswith(b.casefold()+"/")
                    for a in paths for b in paths if a!=b))


def integer(v,low,high):
    return type(v) is int and low<=v<=high


@dataclass(frozen=True)
class Grant:
    # Host-owned, immutable; not a bearer token or something the model mints.
    authority_id: str
    source_sha256: str
    agent_id: str
    owner: int
    chat: int
    generation: int
    repository: str
    repository_id: int
    branch: str
    base_sha: str
    paths: tuple[str,...]
    operations: tuple[str,...]
    created_at: int
    expires_at: int
    max_operations: int

    def valid(self):
        return (matches(self.authority_id,ID_RE) and matches(self.source_sha256,DIGEST_RE)
            and isinstance(self.agent_id,str) and re.fullmatch(r"bot-[0-9]+",self.agent_id)
            and integer(self.owner,1,2**63-1) and integer(self.chat,-2**63,2**63-1)
            and self.chat!=0 and integer(self.generation,0,2**63-1)
            and matches(self.repository,REPOSITORY)
            and all(p not in (".","..") for p in self.repository.split("/"))
            and integer(self.repository_id,1,2**63-1)
            and matches(self.branch,BRANCH) and self.branch.startswith("agentrelay/"+self.agent_id+"/")
            and matches(self.base_sha,SHA_RE) and paths_valid(self.paths)
            and type(self.operations) is tuple and bool(self.operations)
            and all(op in OPERATIONS for op in self.operations)
            and len(set(self.operations))==len(self.operations)
            and integer(self.created_at,1,2**63-1)
            and integer(self.expires_at,self.created_at+1,self.created_at+86400)
            and integer(self.max_operations,1,200))

    def digest(self):
        return manifest_digest(dict(schema=GRANT_SCHEMA,**asdict(self)))


@dataclass(frozen=True)
class Facts:
    # Independently obtained current facts. None for absent branch is ONLY
    # valid when branch_observed is True, never inferred from a failed read.
    active: bool
    generation: int
    owner: int
    chat: int
    agent_id: str
    now: int
    repository_id: int
    branch_observed: bool
    head_sha: str | None
    used_operations: int


@dataclass(frozen=True)
class Edit:
    path: str
    expected_blob: str | None
    text: str


@dataclass(frozen=True)
class Request:
    request_id: str
    authority_sha256: str
    operation: str
    repository: str
    branch: str
    expected_sha: str
    path: str | None = None
    edits: tuple[Edit,...] = ()


class RequestRejected(ValueError):
    pass


def parse_request(raw):
    """Reject duplicates, extras, arbitrary URLs, shell commands, and raw refs."""
    try:
        if not isinstance(raw,str) or len(raw.encode("utf-8"))>MAX_REQUEST_BYTES:
            raise RequestRejected("request_size")
        v=decode(raw)
        if not isinstance(v,dict):
            raise RequestRejected("request_fields")
        common={"schema","request_id","authority_sha256","operation","repository","branch","expected_sha"}
        op=v.get("operation")
        extra={"read_file":{"path"},"create_branch":set(),"commit_files":{"edits"}}
        if not isinstance(op,str) or op not in extra or set(v)!=common|extra[op]:
            raise RequestRejected("request_fields")
        if (v["schema"]!=SCHEMA or not matches(v["request_id"],ID_RE)
                or not matches(v["authority_sha256"],DIGEST_RE)
                or not matches(v["repository"],REPOSITORY) or not matches(v["branch"],BRANCH)
                or not matches(v["expected_sha"],SHA_RE)):
            raise RequestRejected("request_identity")
        path=v.get("path")
        edits=[]
        if op=="read_file" and not path_valid(path):
            raise RequestRejected("path")
        if op=="commit_files":
            items=v["edits"]
            if not isinstance(items,list) or not 1<=len(items)<=MAX_EDITS:
                raise RequestRejected("edit_count")
            for item in items:
                if not isinstance(item,dict) or set(item)!={"path","expected_blob","text"}:
                    raise RequestRejected("edit_fields")
                if (not path_valid(item["path"])
                        or (item["expected_blob"] is not None and not matches(item["expected_blob"],SHA_RE))
                        or not isinstance(item["text"],str) or "\x00" in item["text"]
                        or len(item["text"].encode("utf-8"))>MAX_FILE_BYTES):
                    raise RequestRejected("edit_value")
                edits.append(Edit(**item))
            if not paths_valid(tuple(e.path for e in edits)):
                raise RequestRejected("edit_paths")
        return Request(v["request_id"],v["authority_sha256"],op,v["repository"],
                       v["branch"],v["expected_sha"],path,tuple(edits))
    except RequestRejected:
        raise
    except (ValueError,TypeError,UnicodeError,RecursionError) as exc:
        raise RequestRejected("request_format") from exc


@dataclass(frozen=True)
class Decision:
    outcome: str
    reason: str
    request_sha256: str | None = None
    execution_authorized: bool = False


def evaluate(grant,raw,facts):
    """Pure policy only; fresh reservation and compare-and-swap are later gates."""
    def deny(reason):
        return Decision("deny",reason)
    if type(grant) is not Grant or not grant.valid():
        return deny("invalid_authority")
    try:
        req=parse_request(raw)
    except RequestRejected as exc:
        return deny(str(exc))
    if (type(facts) is not Facts or facts.active is not True
            or type(facts.generation) is not int or facts.generation!=grant.generation
            or type(facts.owner) is not int or facts.owner!=grant.owner
            or type(facts.chat) is not int or facts.chat!=grant.chat
            or facts.agent_id!=grant.agent_id
            or not integer(facts.now,grant.created_at,grant.expires_at-1)):
        return deny("authority_not_live")
    if not integer(facts.used_operations,0,grant.max_operations-1):
        return deny("budget_exhausted")
    if (req.authority_sha256!=grant.digest() or req.repository!=grant.repository
            or type(facts.repository_id) is not int or facts.repository_id!=grant.repository_id
            or req.branch!=grant.branch or req.operation not in grant.operations):
        return deny("scope_mismatch")
    if facts.branch_observed is not True or (facts.head_sha is not None and not matches(facts.head_sha,SHA_RE)):
        return deny("branch_unobserved")
    if req.operation=="create_branch":
        if facts.head_sha is not None or req.expected_sha!=grant.base_sha:
            return deny("branch_not_absent_or_base_mismatch")
    elif req.operation=="commit_files":
        if facts.head_sha is None or req.expected_sha!=facts.head_sha:
            return deny("head_mismatch")
        if any(e.path not in grant.paths for e in req.edits):
            return deny("path_outside_scope")
    else:
        if req.expected_sha not in (grant.base_sha,facts.head_sha):
            return deny("read_ref_outside_scope")
        if req.path not in grant.paths:
            return deny("path_outside_scope")
    # Bind exact normalized payload, including every edit and expected blob.
    return Decision("allow_preview","within_typed_scope",manifest_digest(asdict(req)))
