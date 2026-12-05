"""SEC-02c: durable logical operation debits in the existing Host journal.

The Host supplies immutable authority and a trusted local facts reader.
Neither a model nor this ledger can grant mission authority. No network I/O
under ControlState or SQLite locks. One paid reservation per operation; no
automatic replay, refunds, or uncertainty resolution.
"""
from contextlib import closing
from dataclasses import asdict, dataclass, replace
import uuid

from capability_gateway import Grant,Facts,evaluate,parse_request
from collaboration_protocol import decode,encode,manifest_digest,matches,SHA_RE,DIGEST_RE
from github_gateway_read import ObservationRejected,Preflight,node_id
from github_gateway_mutation import Submission,MutationResult

MUTATIONS=("create_branch","commit_files")


@dataclass(frozen=True)
class Reservation:
    request_id: str
    attempt_id: str
    authority_id: str
    authority_sha256: str
    request_sha256: str
    ordinal: int
    facts: Facts


class GatewayLedger:
    def __init__(self,journal,control):
        self.journal=journal
        self.control=control
        with closing(journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            journal._check_identity(db)
            db.execute("""CREATE TABLE IF NOT EXISTS gateway_authorities(
                authority_id TEXT PRIMARY KEY, digest TEXT NOT NULL, body BLOB NOT NULL,
                source_sha256 TEXT NOT NULL, repository_id INTEGER NOT NULL, branch TEXT NOT NULL,
                UNIQUE(source_sha256,repository_id,branch))""")
            db.execute("""CREATE TABLE IF NOT EXISTS gateway_operations(
                request_id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL UNIQUE,
                authority_id TEXT NOT NULL, request_sha256 TEXT NOT NULL,
                repository_id INTEGER NOT NULL, branch TEXT NOT NULL,
                operation TEXT NOT NULL, ordinal INTEGER NOT NULL,
                state TEXT NOT NULL CHECK(state IN
                    ('reserved','submitted','observed','uncertain','not_submitted','abandoned')),
                submission BLOB, result BLOB,
                UNIQUE(authority_id,ordinal))""")
            db.execute("""CREATE INDEX IF NOT EXISTS gateway_branch_state
                ON gateway_operations(repository_id,branch,state)""")

    def _write(self,generation,fn):
        def run():
            with closing(self.journal._connect()) as db,db:
                db.execute("BEGIN IMMEDIATE")
                self.journal._check_identity(db)
                return fn(db)
        return self.control.admit(generation,run)

    def _scope(self,db,grant,raw,facts_reader,ordinal):
        # Called under control lock; facts_reader must not reacquire that
        # lock or use remote I/O. Later mission integration supplies it.
        facts=facts_reader(db,grant)
        if type(facts) is not Facts:
            return None
        req=parse_request(raw)
        facts=replace(facts,repository_id=grant.repository_id,branch_observed=True,
            head_sha=None if req.operation=="create_branch" else req.expected_sha,
            used_operations=ordinal-1)
        return facts if evaluate(grant,raw,facts).outcome=="allow_preview" else None

    def reserve(self,grant,raw,*,facts_reader):
        if (type(grant) is not Grant or not grant.valid()
                or grant.agent_id!=self.journal.agent_id):
            return None
        req=parse_request(raw)
        digest=manifest_digest(asdict(req))
        body=encode(asdict(grant))
        def claim(db):
            old=db.execute("SELECT digest,body FROM gateway_authorities WHERE authority_id=?",
                (grant.authority_id,)).fetchone()
            if old is not None and old!=(grant.digest(),body):
                return None
            if db.execute("SELECT 1 FROM gateway_operations WHERE request_id=?",(req.request_id,)).fetchone():
                return None
            used=db.execute("SELECT count(*) FROM gateway_operations WHERE authority_id=?",
                (grant.authority_id,)).fetchone()[0]
            if used>=grant.max_operations:
                return None
            facts=self._scope(db,grant,raw,facts_reader,used+1)
            if facts is None:
                return None
            if req.operation in MUTATIONS and db.execute("""SELECT 1 FROM gateway_operations
                WHERE repository_id=? AND branch=? AND operation IN ('create_branch','commit_files')
                AND state IN ('reserved','submitted','uncertain')""",
                (grant.repository_id,grant.branch)).fetchone():
                return None
            if old is None:
                if db.execute("""SELECT 1 FROM gateway_authorities
                    WHERE source_sha256=? AND repository_id=? AND branch=?""",
                    (grant.source_sha256,grant.repository_id,grant.branch)).fetchone():
                    return None
                db.execute("INSERT INTO gateway_authorities VALUES (?,?,?,?,?,?)",
                    (grant.authority_id,grant.digest(),body,grant.source_sha256,grant.repository_id,grant.branch))
            ticket=Reservation(req.request_id,uuid.uuid4().hex,grant.authority_id,
                grant.digest(),digest,used+1,facts)
            db.execute("""INSERT INTO gateway_operations
                (request_id,attempt_id,authority_id,request_sha256,repository_id,branch,operation,ordinal,state)
                VALUES (?,?,?,?,?,?,?,?,'reserved')""",
                (req.request_id,ticket.attempt_id,grant.authority_id,digest,grant.repository_id,
                 grant.branch,req.operation,ticket.ordinal))
            return ticket
        return self._write(grant.generation,claim)

    def _row(self,db,ticket):
        return db.execute("""SELECT o.state,o.submission,o.operation,o.ordinal,a.digest,a.body
            FROM gateway_operations o JOIN gateway_authorities a ON a.authority_id=o.authority_id
            WHERE o.request_id=? AND o.attempt_id=? AND o.authority_id=? AND o.request_sha256=?""",
            (ticket.request_id,ticket.attempt_id,ticket.authority_id,ticket.request_sha256)).fetchone()

    def _live(self,db,ticket,grant,raw,facts_reader,states):
        row=self._row(db,ticket)
        req=parse_request(raw)
        if (not row or row[0] not in states
                or row[2]!=req.operation or row[3]!=ticket.ordinal
                or row[4]!=ticket.authority_sha256 or row[4]!=grant.digest()
                or row[5]!=encode(asdict(grant))
                or ticket.request_sha256!=manifest_digest(asdict(req))
                or ticket.request_id!=req.request_id):
            return False
        used=db.execute("SELECT count(*) FROM gateway_operations WHERE authority_id=?",
            (grant.authority_id,)).fetchone()[0]
        if not 1<=ticket.ordinal<=used<=grant.max_operations:
            return False
        return self._scope(db,grant,raw,facts_reader,ticket.ordinal) is not None

    def permitted(self,ticket,grant,raw,*,facts_reader):
        return self._write(grant.generation,lambda db:self._live(
            db,ticket,grant,raw,facts_reader,("reserved","submitted"))) is True

    def begin_submission(self,ticket,grant,raw,submission,*,facts_reader,submission_guard=None):
        req=parse_request(raw)
        s=submission
        if (type(s) is not Submission or req.operation not in MUTATIONS
                or s.authority_sha256!=ticket.authority_sha256
                or s.request_id!=ticket.request_id or s.request_sha256!=ticket.request_sha256
                or s.operation!=req.operation or not node_id(s.repository_node_id)
                or not matches(s.expected_tree,SHA_RE) or not matches(s.mutation_sha256,DIGEST_RE)
                or (req.operation=="create_branch" and (s.ref_node_id is not None or s.expected_head is not None))
                or (req.operation=="commit_files" and (not node_id(s.ref_node_id)
                    or s.expected_head!=req.expected_sha))):
            return False
        def begin(db):
            if not self._live(db,ticket,grant,raw,facts_reader,("reserved",)):
                return False
            if submission_guard is not None and submission_guard(db,s) is not True:
                return False
            return db.execute("""UPDATE gateway_operations SET state='submitted',submission=?
                WHERE request_id=? AND attempt_id=? AND state='reserved'""",
                (encode(asdict(s)),ticket.request_id,ticket.attempt_id)).rowcount==1
        return self._write(grant.generation,begin) is True

    def finish(self,ticket,result=None):
        """Trusted transport observations only; no new authority, even after stop.

        Do not acquire the control lock: historical results must survive stop.
        A crash before this commit leaves the prior durable state.
        """
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            row=self._row(db,ticket)
            if not row or row[0] not in ("reserved","submitted"):
                return False
            state,submission,op=row[:3]
            record=None
            end="not_submitted" if state=="reserved" else "uncertain"
            if type(result) is MutationResult and op in MUTATIONS:
                s=result.submission
                if (type(s) is not Submission or s.request_id!=ticket.request_id
                        or s.request_sha256!=ticket.request_sha256
                        or s.authority_sha256!=ticket.authority_sha256 or s.operation!=op):
                    return False
                if state=="submitted":
                    if submission!=encode(asdict(s)):
                        return False
                    if (result.state=="observed" and matches(result.commit_sha,SHA_RE)
                            and result.tree_sha==s.expected_tree and node_id(result.ref_node_id)
                            and (op!="commit_files" or result.ref_node_id==s.ref_node_id)):
                        end="observed"
                        record=dict(commit_sha=result.commit_sha,tree_sha=result.tree_sha,
                            ref_node_id=result.ref_node_id,reason=result.reason,
                            authority_live_after=result.authority_live_after)
                    elif result.state=="not_submitted" and result.reason=="authority_changed":
                        end="not_submitted"
                elif result.state!="not_submitted":
                    return False
            elif type(result) is Preflight and op=="read_file" and state=="reserved":
                if result.request_sha256!=ticket.request_sha256 or result.execution_authorized is not False:
                    return False
                end="observed"
                # Do not persist returned source or edit text.
                record=dict(head_sha=result.head_sha,repository_node_id=result.repository_node_id,
                    files=[dict(path=f.path,blob_sha=f.blob_sha) for f in result.files])
            elif result is not None:
                return False
            return db.execute("""UPDATE gateway_operations SET state=?,result=?
                WHERE request_id=? AND attempt_id=? AND state=?""",
                (end,encode(record) if record is not None else None,
                 ticket.request_id,ticket.attempt_id,state)).rowcount==1

    def recover(self):
        """Exclusive Host startup only. Never resend or refund anything."""
        with closing(self.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.journal._check_identity(db)
            a=db.execute("UPDATE gateway_operations SET state='abandoned' WHERE state='reserved'").rowcount
            u=db.execute("UPDATE gateway_operations SET state='uncertain' WHERE state='submitted'").rowcount
            return dict(abandoned=a,uncertain=u)

    def status(self,authority_id):
        with closing(self.journal._connect()) as db:
            self.journal._check_identity(db)
            return [dict(request_id=r[0],ordinal=r[1],operation=r[2],state=r[3],
                result=decode(r[4]) if r[4] else None) for r in db.execute("""
                SELECT request_id,ordinal,operation,state,result FROM gateway_operations
                WHERE authority_id=? ORDER BY ordinal""",(authority_id,))]


class GatewayRunner:
    """Trusted Host seam, not a public/model endpoint or autonomous scheduler."""
    def __init__(self,ledger,adapter,facts_reader,*,submission_guard=None,refresh_facts=None,
                 remote_gate=None):
        self.ledger,self.adapter,self.facts_reader=ledger,adapter,facts_reader
        self.submission_guard=submission_guard
        self.refresh_facts=refresh_facts
        self.remote_gate=remote_gate

    def _reader(self):
        # Obtain a new policy BEFORE entering ControlState / EventJournal.
        # Never call a cross-journal policy reader while holding these locks.
        try:
            reader=self.refresh_facts() if self.refresh_facts is not None else self.facts_reader
            return reader if callable(reader) else None
        except Exception:
            return None

    def run(self,grant,raw):
        reader=self._reader()
        if reader is None:
            return None
        ticket=self.ledger.reserve(grant,raw,facts_reader=reader)
        if ticket is None:
            return None
        req=parse_request(raw)
        remote_check=None
        def fresh():
            try:
                return remote_check is None or remote_check() is True
            except Exception:
                return False
        def permitted():
            reader=self._reader()
            return (reader is not None and fresh()
                and self.ledger.permitted(ticket,grant,raw,facts_reader=reader))
        def begin(s):
            nonlocal remote_check
            if self.remote_gate is not None:
                try:
                    remote_check=self.remote_gate()
                    if not callable(remote_check):
                        return False
                except Exception:
                    return False
            reader=self._reader()
            return (reader is not None and fresh()
                and self.ledger.begin_submission(ticket,grant,raw,s,facts_reader=reader,
                    submission_guard=self.submission_guard))
        try:
            if req.operation=="read_file":
                result=self.adapter.preflight(grant,raw,ticket.facts,permitted=permitted)
                # Historical read can be journaled, but stale source is not returned.
                deliver=permitted()
            else:
                result=self.adapter.execute(grant,raw,ticket.facts,
                    permitted=permitted,begin_submission=begin)
                deliver=True
        except (ObservationRejected,ValueError,OSError):
            self.ledger.finish(ticket)
            return None
        if not self.ledger.finish(ticket,result):
            raise RuntimeError("gateway_result_not_recorded")
        return result if deliver else None
