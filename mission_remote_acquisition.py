"""SEC-02f5b: one-shot remote evidence acquisition in the MissionStore journal.

No new grant, worker turn, model call, mutation or completion authority.
Network reads happen outside the journal and control locks. The Host must
supply a fresh policy and its protected project mapping on every gate.
"""
from contextlib import closing

from collaboration_protocol import encode, decode
from mission_continuation import digest
from mission_remote_evidence import read_checkpoint, valid_observation
from mission_source_evidence import REASONS

SAFE_REASONS=REASONS|frozenset(("remote_evidence_not_admitted",
    "remote_evidence_checkpoint_invalid","remote_evidence_unconfirmed"))


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mission_remote_evidence(
        mission_id TEXT PRIMARY KEY, request BLOB NOT NULL, request_sha256 TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('claimed','observed','unavailable','discarded','interrupted')),
        claimed_at INTEGER NOT NULL, ended_at INTEGER, reason TEXT,
        observation BLOB, observation_sha256 TEXT)""")


def read(db,mid):
    row=db.execute("""SELECT request,request_sha256,state,claimed_at,ended_at,reason,
        observation,observation_sha256 FROM mission_remote_evidence WHERE mission_id=?""",(mid,)).fetchone()
    if row is None:
        return None
    raw,checksum,state,claimed,ended,reason,body,obs_digest=row
    cp=decode(raw)
    obs=decode(body) if body is not None else None
    if (digest(cp)!=checksum or cp["source_request"]["mission_id"]!=mid
            or cp["checkpoint_sha256"]!=digest({k:v for k,v in cp.items() if k!="checkpoint_sha256"})
            or ((state=="observed")!=(obs is not None))
            or (obs is None and obs_digest is not None)
            or (obs is not None and (digest(obs)!=obs_digest or not valid_observation(cp,obs)))):
        raise ValueError("remote evidence journal identity mismatch")
    return dict(request=cp,request_sha256=checksum,state=state,claimed_at=claimed,
                ended_at=ended,reason=reason,observation=obs,observation_sha256=obs_digest)


def summary(db,mid):
    row=read(db,mid)
    if row is None:
        return None
    cp=row["request"]
    # Do not expose source contents through generic mission projections.
    return dict(state=row["state"],reason=row["reason"],commit_sha=cp["source_request"]["commit_sha"],
        checkpoint_sha256=cp["checkpoint_sha256"],observation_sha256=row["observation_sha256"],
        changed_paths=[x["path"] for x in cp["changed_paths"]],
        ci_evidence_kind=cp["ci_evidence_kind"],execution_authorized=False,
        semantic_certification=False)


def status(m):
    row=(m or {}).get("remote_evidence")
    if not row:
        return "Remote Evidence · not_observed"
    return "\n".join(["Remote Evidence · "+row["state"],
        "Commit: "+row["commit_sha"],"Checkpoint: "+row["checkpoint_sha256"],
        "Observation: "+(row["observation_sha256"] or "-"),
        "Paths: "+", ".join(row["changed_paths"]),
        "CI: "+row["ci_evidence_kind"],"Reason: "+(row["reason"] or "-"),
        "Historical evidence only; no execution or semantic certification."])


class Acquisition:
    def __init__(self,store):
        self.store=store

    def _current(self,db,policy,now,projects,*,review_state="ready"):
        self.store._refresh(db,policy,now)
        m=self.store._with_cognition(db,self.store._row(db.execute(
            "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))
        if (not m or policy.execution_enabled is not True or m["status"]!="active"
                or not m["created_at"]<=now<m["expires_at"]
                or m["generation"]!=policy.generation or m["chat_id"]!=policy.chat_id
                or m["owner_user_id"] not in policy.owners
                or policy.projects.get(m["project"])!=m["repository"]
                or (m.get("review") or {}).get("state")!=review_state
                or m.get("goal_evaluation") or m.get("renewal")
                or m.get("execution_grant") is not True):
            return None
        from project_gateway_scope import remote_origin_live
        if not remote_origin_live(db,m,policy,now):
            return None
        cp=read_checkpoint(db,m)
        if cp is None or projects.get(m["project"])!=(m["repository"],cp["repository_id"]):
            return None
        return cp

    def review_context(self,mid,event_id,policy,projects,*,recovery=False):
        """Private, exact-result projection for one claimed stateless review.

        Returns no raw source on any identity or authority mismatch. This
        deliberately never enters the general MissionStore projection.
        """
        unavailable=dict(state="unavailable",reason="remote_evidence_not_current",
                         execution_authorized=False,semantic_certification=False)
        with closing(self.store.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.store.journal._check_identity(db)
            cp=self._current(db,policy,int(self.store.clock()),projects,
                             review_state="failed" if recovery else "claimed")
            if (not cp or cp["source_request"]["mission_id"]!=mid
                    or cp["source_request"]["event_id"]!=event_id):
                return unavailable
            v=db.execute("SELECT state,event_id FROM mission_reviews WHERE mission_id=?",(mid,)).fetchone()
            if v!=("failed" if recovery else "claimed",event_id):
                return unavailable
            if recovery and not db.execute("""SELECT 1 FROM mission_cognition_recovery
                WHERE mission_id=? AND phase='review' AND event_id=? AND state='claimed'""",
                (mid,event_id)).fetchone():
                return unavailable
            row=read(db,mid)
            if not row or row["state"]!="observed" or row["request"]!=cp:
                return unavailable
            o=row["observation"]
            result=dict(state="observed",checkpoint_sha256=cp["checkpoint_sha256"],
                observation_sha256=row["observation_sha256"],
                commit_sha=cp["source_request"]["commit_sha"],
                parent_sha=cp["source_request"]["parent_sha"],
                tree_sha=cp["source_request"]["commit_tree"],
                allowed_paths=cp["allowed_paths"],changed_paths=cp["changed_paths"],
                source_files=o["source"]["files"],ci=o["ci"],
                ci_evidence_kind=cp["ci_evidence_kind"],execution_authorized=False,
                semantic_certification=False)
            if "base_source" in o:
                result["base_source"]=o["base_source"]
            return result

    def claim(self,policy,projects):
        with closing(self.store.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.store.journal._check_identity(db)
            now=int(self.store.clock())
            cp=self._current(db,policy,now,projects)
            if cp is None:
                return None
            mid=cp["source_request"]["mission_id"]
            if db.execute("""INSERT OR IGNORE INTO mission_remote_evidence
                (mission_id,request,request_sha256,state,claimed_at)
                VALUES (?,?,?,'claimed',?)""",(mid,encode(cp),digest(cp),now)).rowcount!=1:
                return None
            return cp

    def live(self,cp,policy,projects):
        with closing(self.store.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.store.journal._check_identity(db)
            mid=cp["source_request"]["mission_id"]
            row=read(db,mid)
            return bool(row and row["state"]=="claimed" and row["request"]==cp
                and self._current(db,policy,int(self.store.clock()),projects)==cp)

    def finish(self,cp,policy,projects,*,observation=None,reason="",permitted=False):
        with closing(self.store.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.store.journal._check_identity(db)
            now=int(self.store.clock())
            mid=cp["source_request"]["mission_id"]
            row=read(db,mid)
            if not row or row["state"]!="claimed" or row["request"]!=cp:
                return False
            if permitted is not True or self._current(db,policy,now,projects)!=cp:
                state,reason,observation="discarded","grant_or_checkpoint_changed",None
            elif observation is None:
                state="unavailable"
                reason=reason if reason in SAFE_REASONS else "unexpected_error"
            elif not valid_observation(cp,observation):
                state,reason,observation="unavailable","remote_evidence_unconfirmed",None
            else:
                state,reason="observed",None
            return db.execute("""UPDATE mission_remote_evidence SET state=?,ended_at=?,reason=?,
                observation=?,observation_sha256=? WHERE mission_id=? AND state='claimed'""",
                (state,now,reason,encode(observation) if observation is not None else None,
                 digest(observation) if observation is not None else None,mid)).rowcount==1

    def recover(self):
        with closing(self.store.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.store.journal._check_identity(db)
            return db.execute("""UPDATE mission_remote_evidence SET state='interrupted',
                reason='restart_after_claim',ended_at=? WHERE state='claimed'""",
                (int(self.store.clock()),)).rowcount
