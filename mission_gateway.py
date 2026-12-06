"""SEC-02d1: bind a single existing shared native worker turn to Gateway.

Trusted Host-only integration seam. No automatic route selection, CWA calls,
credential provisioning, model endpoint or new mission grant. The caller
must supply an enabled route and fresh local policy snapshot; production
wiring and cross-journal freshness fencing are follow-up work.
"""
from contextlib import closing
from dataclasses import asdict, dataclass
import json

from capability_gateway import Grant,Facts,parse_request,RequestRejected
from collaboration_protocol import decode,encode,manifest_digest,matches,ID_RE,SHA_RE
from collaboration_tasks import valid_origin
from gateway_ledger import GatewayRunner
from mission_authority import permits_worker

MAX_OPERATIONS=12


@dataclass(frozen=True)
class MissionBinding:
    mission_id: str
    work_id: int
    grant: Grant
    base_tree: str


class MissionGateway:
    def __init__(self,store,ledger,*,local_guard=None,remote_guard=None,agency_enabled=False):
        if store.journal is not ledger.journal:
            raise ValueError("gateway_journal_mismatch")
        self.store,self.ledger=store,ledger
        self.local_guard=local_guard
        self.remote_guard=remote_guard
        self.agency_enabled=agency_enabled is True
        with closing(store.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            store.journal._check_identity(db)
            db.execute("""CREATE TABLE IF NOT EXISTS mission_gateway_bindings(
                mission_id TEXT PRIMARY KEY,work_id INTEGER NOT NULL UNIQUE,
                body BLOB NOT NULL)""")

    def _derive(self,db,mid,wid,repository_id,policy,state):
        now=int(self.store.clock())
        self.store._refresh(db,policy,now)
        row=db.execute("""SELECT m.grant_body,d.branch,d.proposal_sha256,
                b.base_ref,b.base_sha,b.base_tree,b.pinned_at
            FROM missions m JOIN mission_dispatch d ON d.mission_id=m.mission_id
            JOIN mission_worker_turns t ON t.mission_id=m.mission_id AND t.turn_no=1
            JOIN mission_base b ON b.mission_id=m.mission_id AND b.work_id=d.work_id
            JOIN mission_integration i ON i.mission_id=m.mission_id
            WHERE m.mission_id=? AND m.status='active' AND d.work_id=?
                AND d.state='bound' AND t.state=? AND i.state='reserved'
                AND i.branch=d.branch AND i.head_sha IS NULL""",(mid,wid,state)).fetchone()
        if not row or policy.execution_enabled is not True:
            return None
        m=json.loads(row[0])
        origin=m.get("shared_origin")
        if (not permits_worker(m,1) or "worker_authority" not in m
                or m.get("base_required") is not True or m.get("integration_branch")!=row[1]
                or m.get("mission_id")!=mid or m.get("agent_id")!=self.store.journal.agent_id
                or m.get("max_tasks")!=1 or m.get("max_worker_turns")!=1
                or not m["created_at"]<=row[6]<=now<m["expires_at"]
                or not matches(row[4],SHA_RE) or not matches(row[5],SHA_RE)):
            return None
        # The production guard checks the project-side consent inside this
        # exact EventJournal transaction. It must not read the dynamic DB.
        if m.get("agency_origin") is not None:
            from project_gateway_scope import live_child
            c=live_child(db,m,policy,now) if self.agency_enabled else None
            if (c is None or c["repository_id"]!=repository_id
                    or c["base"]!={"ref":row[3],"sha":row[4]} or c["base_tree"]!=row[5]):
                return None
            paths=c["paths"]
        else:
            if (not valid_origin(origin) or origin.get("revision") is not None
                    or not origin.get("paths")):
                return None
            if self.local_guard is not None and (
                    not origin.get("dynamic") or self.local_guard(db,origin,policy,now) is not True):
                return None
            paths=origin["paths"]
        # Only the original grant, never an effective renewed lifetime.
        if db.execute("SELECT 1 FROM mission_renewals WHERE mission_id=?",(mid,)).fetchone():
            return None
        source=manifest_digest(dict(mission=m,work_id=wid,proposal_sha256=row[2],
            base_ref=row[3],base_sha=row[4],base_tree=row[5],pinned_at=row[6]))
        g=Grant(mid,source,m["agent_id"],m["owner_user_id"],m["chat_id"],m["generation"],
            m["repository"],repository_id,row[1],row[4],tuple(paths),
            ("read_file","create_branch","commit_files"),m["created_at"],m["expires_at"],MAX_OPERATIONS)
        return MissionBinding(mid,wid,g,row[5]) if g.valid() else None

    @staticmethod
    def _body(binding):
        return encode(asdict(binding))

    def claim(self,mid,wid,repository_id,policy,*,enabled=False):
        """Consume the EXISTING reserved first worker turn exactly once."""
        if (enabled is not True or not matches(mid,ID_RE)
                or type(wid) is not int or wid<=0
                or type(repository_id) is not int or repository_id<=0):
            return None
        def reserve():
            with closing(self.store.journal._connect()) as db,db:
                db.execute("BEGIN IMMEDIATE")
                self.store.journal._check_identity(db)
                binding=self._derive(db,mid,wid,repository_id,policy,"reserved")
                if binding is None or db.execute(
                    "SELECT 1 FROM mission_gateway_bindings WHERE mission_id=? OR work_id=?",(mid,wid)).fetchone():
                    return None
                if db.execute("""UPDATE mission_worker_turns SET state='invocation_started'
                    WHERE mission_id=? AND turn_no=1 AND state='reserved'""",(mid,)).rowcount!=1:
                    return None
                db.execute("INSERT INTO mission_gateway_bindings VALUES (?,?,?)",
                    (mid,wid,self._body(binding)))
                return binding
        return self.ledger.control.admit(policy.generation,reserve)

    def _facts(self,db,binding,grant,policy,req):
        if grant!=binding.grant:
            return None
        row=db.execute("SELECT body FROM mission_gateway_bindings WHERE mission_id=? AND work_id=?",
            (binding.mission_id,binding.work_id)).fetchone()
        if row!=(self._body(binding),):
            return None
        current=self._derive(db,binding.mission_id,binding.work_id,grant.repository_id,
            policy,"invocation_started")
        if current!=binding:
            return None
        # One branch creation and one direct-child commit fit the existing
        # first-task lineage contract. No additional worker iterations.
        history=db.execute("""SELECT operation,state,result FROM gateway_operations
            WHERE authority_id=? AND operation IN ('create_branch','commit_files') AND state='observed'
            ORDER BY ordinal""",(grant.authority_id,)).fetchall()
        created=None
        committed=None
        for op,_,raw in history:
            if not raw:
                return None
            v=decode(raw)
            if op=="create_branch":
                if created is not None or committed is not None or v.get("commit_sha")!=grant.base_sha or v.get("tree_sha")!=binding.base_tree:
                    return None
                created=v
            else:
                if created is None or committed is not None or not matches(v.get("commit_sha"),SHA_RE):
                    return None
                committed=v
        if req.operation=="create_branch":
            if created is not None or committed is not None:
                return None
        elif req.operation=="commit_files":
            if created is None or committed is not None or req.expected_sha!=grant.base_sha:
                return None
        elif req.expected_sha not in (grant.base_sha,(committed or {}).get("commit_sha")):
            return None
        return Facts(True,grant.generation,grant.owner,grant.chat,grant.agent_id,
            int(self.store.clock()),grant.repository_id,False,None,0)

    def _submission_guard(self,db,binding,s):
        if s.operation=="create_branch":
            return s.expected_tree==binding.base_tree
        if s.operation!="commit_files":
            return False
        row=db.execute("""SELECT submission,result FROM gateway_operations
            WHERE authority_id=? AND operation='create_branch' AND state='observed'""",
            (binding.grant.authority_id,)).fetchall()
        if len(row)!=1 or not all(row[0]):
            return False
        original,result=map(decode,row[0])
        return (s.repository_node_id==original["repository_node_id"]
            and s.ref_node_id==result["ref_node_id"]
            and s.expected_head==binding.grant.base_sha)

    def _agency_origin(self,binding):
        with closing(self.store.journal._connect()) as db:
            self.store.journal._check_identity(db)
            row=db.execute("SELECT grant_body FROM missions WHERE mission_id=?",
                           (binding.mission_id,)).fetchone()
            return json.loads(row[0]).get("agency_origin") if row else None

    def _agency_root_gate(self,binding,adapter,policy_reader):
        """Fresh Git ref observation outside control and journal write locks."""
        from project_gateway_scope import live_child
        from github_gateway_read import node_id
        import time
        start=time.monotonic()
        g=binding.grant
        def current():
            if (not self.agency_enabled or not self.ledger.control.permits(g.generation)
                    or not 0<=time.monotonic()-start<=30):
                return None
            policy=policy_reader()
            with closing(self.store.journal._connect()) as db:
                self.store.journal._check_identity(db)
                row=db.execute("SELECT grant_body FROM missions WHERE mission_id=? AND status='active'",
                               (binding.mission_id,)).fetchone()
                if not row:
                    return None
                m=json.loads(row[0])
                c=live_child(db,m,policy,int(self.store.clock()))
                if (c is None or c["repository_id"]!=g.repository_id
                        or c["base"]["sha"]!=g.base_sha or c["base_tree"]!=binding.base_tree
                        or tuple(c["paths"])!=g.paths):
                    return None
                return c
        c=current()
        if c is None:
            return None
        def permitted():
            return current()==c
        obs=adapter.project_root(g.repository,g.repository_id,c["base"],c["base_tree"],
                                 permitted=permitted)
        if (not isinstance(obs,dict) or obs.get("repository")!=g.repository
                or obs.get("repository_id")!=g.repository_id or obs.get("base")!=c["base"]
                or obs.get("base_tree")!=c["base_tree"] or obs.get("root_observed") is not True
                or obs.get("execution_authorized") is not False
                or not node_id(obs.get("repository_node_id")) or not node_id(obs.get("ref_node_id"))
                or not permitted()):
            return None
        return permitted

    def run(self,binding,raw,policy,adapter,*,enabled=False,policy_reader=None):
        """One Host-selected operation, with fresh local policy per gate.

        The production route requires a policy reader. Static policy remains
        only a compatibility seam for offline fixtures without local_guard.
        No network or cross-journal policy acquisition inside ledger locks.
        """
        if enabled is not True or type(binding) is not MissionBinding:
            return None
        try:
            req=parse_request(raw)
        except RequestRejected:
            return None
        agency=self._agency_origin(binding) is not None
        if (agency or self.local_guard is not None) and not callable(policy_reader):
            return None
        if agency and not self.agency_enabled:
            return None
        def reader():
            current=policy_reader() if policy_reader is not None else policy
            if (current is None or current.generation!=binding.grant.generation
                    or current.execution_enabled is not True):
                return None
            return lambda db,grant:self._facts(db,binding,grant,current,req)
        return GatewayRunner(self.ledger,adapter,None,refresh_facts=reader,
            remote_gate=(lambda:self._agency_root_gate(binding,adapter,policy_reader)) if agency else
                ((lambda:self.remote_guard(binding,policy_reader)) if self.remote_guard is not None else None),
            submission_guard=lambda db,s:self._submission_guard(db,binding,s)).run(binding.grant,raw)
