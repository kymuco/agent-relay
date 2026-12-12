"""SEC-02f5d2: durable, one-shot remote goal assessment, not completion.

All state changes use the existing identity-checked MissionStore journal.
The Host holds ControlState admission around claims and final persistence,
but never around model I/O. No automatic retry, refund, local execution,
new developer task, merge or formal finish.
"""
from contextlib import closing
import json

from collaboration_protocol import encode, decode
from mission_continuation import digest
from mission_goal_evaluation import GoalEvaluationError
from mission_remote_goal import (SCHEMA, SCOPED_PROTOCOL, SCOPED_PURPOSE, DIRECT_ASSESSMENT, attempt_id,
    candidate, candidate_for_request, parse, prompt)

FAILURES=frozenset(("transport_failed","turn_failed","contract_unavailable",
    "format_length","format_json","format_fields","contract_mismatch",
    "criterion_coverage","criterion_fields","criterion_identity",
    "criterion_status","criterion_reason","evidence_identity",
    "observed_evidence_required","remote_evidence_required","receipt_unverified"))


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mission_remote_goal_attempts(
        mission_id TEXT PRIMARY KEY, request BLOB NOT NULL, request_sha256 TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('claimed','observed','failed','discarded','interrupted')),
        claimed_at INTEGER NOT NULL, ended_at INTEGER, reason TEXT,
        evaluation BLOB, evaluation_sha256 TEXT)""")
    # One immutable predecessor, never a reset or refund.
    db.execute("""CREATE TABLE IF NOT EXISTS mission_remote_goal_history(
        mission_id TEXT PRIMARY KEY, request BLOB NOT NULL, request_sha256 TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state='observed'),
        claimed_at INTEGER NOT NULL, ended_at INTEGER NOT NULL, reason TEXT,
        evaluation BLOB NOT NULL, evaluation_sha256 TEXT NOT NULL,
        next_request_sha256 TEXT NOT NULL)""")


def _read_attempt(db,mid,*,history=False):
    table="mission_remote_goal_history" if history else "mission_remote_goal_attempts"
    row=db.execute(f"""SELECT request,request_sha256,state,claimed_at,ended_at,reason,
        evaluation,evaluation_sha256 FROM {table} WHERE mission_id=?""",(mid,)).fetchone()
    if row is None:
        return None
    raw,checksum,state,claimed,ended,reason,body,result_digest=row
    req=decode(raw)
    result=decode(body) if body is not None else None
    if (digest(req)!=checksum or req["schema"]!=SCHEMA or req["mission_id"]!=mid
            or ("cognition_protocol" in req and req["cognition_protocol"]!=SCOPED_PROTOCOL)
            or ("assessment_mode" in req and (req["assessment_mode"]!=DIRECT_ASSESSMENT
                or req.get("cognition_protocol")!=SCOPED_PROTOCOL))
            or req["execution_authorized"] is not False or req["formal_finish_authorized"] is not False
            or type(req["used_decisions_before"]) is not int or type(req["max_decisions"]) is not int
            or not 0<=req["used_decisions_before"]<req["max_decisions"]
            or type(claimed) is not int or (state=="claimed")!=(ended is None)
            or (ended is not None and (type(ended) is not int or ended<claimed))
            or (state=="observed")!=(result is not None)
            or (result is None and result_digest is not None)):
        raise ValueError("remote goal journal identity mismatch")
    if result is not None:
        if (digest(result)!=result_digest
                or result["evaluation_sha256"]!=digest({k:v for k,v in result.items() if k!="evaluation_sha256"})
                or any(result[k]!=req[k] for k in ("mission_id","manifest_sha256","contract_sha256"))
                or result["assessment_only"] is not True or result["execution_authorized"] is not False
                or result["formal_finish_authorized"] is not False):
            raise ValueError("remote goal assessment identity mismatch")
    return dict(request=req,request_sha256=checksum,state=state,claimed_at=claimed,
        ended_at=ended,reason=reason,evaluation=result,evaluation_sha256=result_digest)


def read(db,mid):
    row=_read_attempt(db,mid)
    prior=_read_attempt(db,mid,history=True)
    if prior is not None:
        link=db.execute("SELECT next_request_sha256 FROM mission_remote_goal_history WHERE mission_id=?",(mid,)).fetchone()
        old=prior["request"]
        if (row is None or prior["state"]!="observed" or not link
                or link[0]!=row["request_sha256"]
                or prior["evaluation"]["all_satisfied"]
                or row["claimed_at"]<prior["ended_at"]
                or row["request"]["used_decisions_before"]!=old["used_decisions_before"]+1
                or row["request"]["contract_sha256"]==old["contract_sha256"]
                or any(row["request"][k]!=old[k] for k in old if k not in
                       ("used_decisions_before","contract_sha256","remote_basis_sha256"))):
            raise ValueError("remote goal reassessment lineage mismatch")
    return row


def summary(db,mid):
    row=read(db,mid)
    if row is None:
        return None
    req=row["request"]
    result=row["evaluation"]
    # Raw source, model text and free-form reasons never enter generic
    # mission projections or public status. Full normalized assessment
    # remains in the owner Host journal.
    out=dict(state=row["state"],reason=row["reason"],request_sha256=row["request_sha256"],
        contract_sha256=req["contract_sha256"],commit_sha=req["head_sha"],
        evaluation_sha256=row["evaluation_sha256"],
        criteria=[dict(criterion_id=x["criterion_id"],status=x["status"])
                  for x in result["criteria"]] if result else [],
        decision_debits=1+int(_read_attempt(db,mid,history=True) is not None),
        execution_authorized=False,formal_finish_authorized=False)
    if req.get("assessment_mode")==DIRECT_ASSESSMENT:
        out["assessment_mode"]=DIRECT_ASSESSMENT
    return out


def status(m):
    row=(m or {}).get("remote_goal")
    if not row:
        return "Remote Goal Evaluation · not_started"
    lines=["Remote Goal Evaluation · "+row["state"],
        "Commit: "+row["commit_sha"],"Contract: "+row["contract_sha256"],
        "Evaluation: "+(row["evaluation_sha256"] or "-"),
        "Reason: "+(row["reason"] or "-"),"Decision debits: "+str(row["decision_debits"])]
    lines.extend(x["criterion_id"]+" · "+x["status"] for x in row["criteria"])
    lines.append("Assessment only; no completion, execution, merge or semantic certification.")
    return "\n".join(lines)


class RemoteGoal:
    def __init__(self,store,*,scoped_exchange=False):
        if type(scoped_exchange) is not bool:
            raise ValueError("remote_goal_protocol")
        self.store=store
        self.scoped_exchange=scoped_exchange

    def _mission(self,db,policy,now):
        self.store._refresh(db,policy,now)
        return self.store._with_cognition(db,self.store._row(db.execute(
            "SELECT grant_body,status,ended_at,end_reason FROM missions WHERE status='active'").fetchone()))

    def claim(self,policy,projects):
        with closing(self.store.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.store.journal._check_identity(db)
            now=int(self.store.clock())
            m=self._mission(db,policy,now)
            if not m:
                return None
            mid=m["mission_id"]
            old=read(db,mid)
            if old is None:
                eligible=candidate(db,m,policy,projects,now,scoped_exchange=self.scoped_exchange)
            else:
                eligible=self._reassessment(db,m,old,policy,projects,now)
            if eligible is None:
                return None
            req,_=eligible
            if self.scoped_exchange:
                req={**req,"cognition_protocol":SCOPED_PROTOCOL}
            if old is not None:
                # Atomic archival and new paid claim. If insertion fails, the
                # enclosing transaction rolls back both changes.
                db.execute("""INSERT INTO mission_remote_goal_history
                    SELECT mission_id,request,request_sha256,state,claimed_at,ended_at,
                           reason,evaluation,evaluation_sha256,?
                    FROM mission_remote_goal_attempts WHERE mission_id=?""",(digest(req),mid))
                db.execute("DELETE FROM mission_remote_goal_attempts WHERE mission_id=?",(mid,))
            db.execute("""INSERT INTO mission_remote_goal_attempts
                (mission_id,request,request_sha256,state,claimed_at)
                VALUES (?,?,?,'claimed',?)""",(mid,encode(req),digest(req),now))
            return req

    @staticmethod
    def _reassessment(db,m,old,policy,projects,now):
        """Exactly one v1 -> v2 evidence upgrade under the original live grant.

        Not a general retry: only an observed, partial, exactly revalidated
        v1 assessment, no failed/ambiguous sends or v2 retries, no renewal.
        """
        if (old["state"]!="observed" or _read_attempt(db,m["mission_id"],history=True)
                or m.get("completion_attempt") or m.get("renewal")
                or not m["created_at"]<=old["claimed_at"]<=old["ended_at"]<=now
                or old["ended_at"]>=m["expires_at"]
                or m["used_decisions"]!=old["request"]["used_decisions_before"]+1
                or (m.get("remote_goal") or {}).get("request_sha256")!=old["request_sha256"]
                or (m.get("remote_goal") or {}).get("evaluation_sha256")!=old["evaluation_sha256"]):
            return None
        ev=old["evaluation"]
        statuses={x["status"] for x in ev["criteria"]}
        if ev["all_satisfied"] or "partial" not in statuses or not statuses<={"satisfied","partial"}:
            return None
        basis={k:v for k,v in m.items() if k!="remote_goal"}
        previous=candidate(db,{**basis,"used_decisions":basis["used_decisions"]-1},
                           policy,projects,now,version=1)
        if previous is None or previous[0]!=old["request"]:
            return None
        try:
            payload={k:ev[k] for k in ("schema_version","manifest_sha256","contract_sha256","criteria")}
            if parse(json.dumps(payload,ensure_ascii=False),previous[1])!=ev:
                return None
        except (ValueError,TypeError,KeyError):
            return None
        current=candidate(db,basis,policy,projects,now,version=2)
        if (current is None or current[0]["contract_sha256"]==old["request"]["contract_sha256"]
                or current[1]["remote_basis"].get("evidence_version")!=2
                or any(current[0][k]!=old["request"][k] for k in old["request"] if k not in
                       ("used_decisions_before","contract_sha256","remote_basis_sha256"))):
            return None
        return current

    def _current(self,db,req,policy,projects,now):
        row=read(db,req["mission_id"])
        if (not row or row["state"]!="claimed" or row["request"]!=req
                or (self.scoped_exchange and req.get("cognition_protocol")!=SCOPED_PROTOCOL)):
            return None
        m=self._mission(db,policy,now)
        if (not m or m["mission_id"]!=req["mission_id"]
                or m["used_decisions"]!=req["used_decisions_before"]+1
                or (m.get("remote_goal") or {}).get("request_sha256")!=digest(req)):
            return None
        # The sole paid claim changes only this budget/projection. Rebuild
        # the exact preclaim contract, including all evidence identities.
        basis={k:v for k,v in m.items() if k!="remote_goal"}
        basis["used_decisions"]-=1
        current=candidate_for_request(db,basis,policy,projects,now,req)
        if current is None or current[0]!=req:
            return None
        return basis,current[1]

    def prompt_for(self,req,policy,projects):
        """Private read under admission immediately before stateless I/O."""
        with closing(self.store.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.store.journal._check_identity(db)
            live=self._current(db,req,policy,projects,int(self.store.clock()))
            if live is None:
                return None
            return prompt(*live,semantic=req.get("cognition_protocol")==SCOPED_PROTOCOL)

    def dispatch_live(self,db,req,policy,projects,original):
        """Same transaction as Gateway reservation/ACK; no nested connection."""
        live=self._current(db,req,policy,projects,int(self.store.clock()))
        return bool(live and req.get("cognition_protocol")==SCOPED_PROTOCOL
                    and prompt(*live,semantic=True)==original)

    def finish(self,req,policy,projects,*,text=None,conversation_id=None,
               reason="turn_failed",permitted=False):
        with closing(self.store.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.store.journal._check_identity(db)
            now=int(self.store.clock())
            row=read(db,req["mission_id"])
            if not row or row["state"]!="claimed" or row["request"]!=req:
                return False
            live=self._current(db,req,policy,projects,now) if permitted is True else None
            result=None
            if live is None:
                state,reason="discarded","grant_or_checkpoint_changed"
            elif req.get("cognition_protocol")==SCOPED_PROTOCOL:
                # Version selection is durable Host metadata, never a caller
                # flag or response field. Raw caller text cannot be admitted.
                if text is not None:
                    state,reason="failed","receipt_unverified"
                elif conversation_id is None:
                    state,reason="failed",reason if reason in FAILURES else "turn_failed"
                else:
                    try:
                        from gateway_cwa_receipts import verified_text
                        from cwa_decision_receipts import render_prompt
                        original=prompt(*live,semantic=True)
                        raw=verified_text(db,attempt_id=attempt_id(req),purpose=SCOPED_PURPOSE,
                            generation=req["generation"],snapshot=encode(req),
                            wire_prompt=render_prompt(original),conversation_id=conversation_id)
                    except (ValueError,TypeError,KeyError,AttributeError,RecursionError,UnicodeError):
                        state,reason="failed","receipt_unverified"
                    else:
                        try:
                            result=parse(raw,live[1],semantic=True)
                            state,reason="observed",None
                        except GoalEvaluationError as exc:
                            state,reason="failed",str(exc) if str(exc) in FAILURES else "turn_failed"
            elif text is None or conversation_id is not None:
                state,reason="failed",reason if reason in FAILURES else "turn_failed"
            else:
                try:
                    result=parse(text,live[1])
                    state,reason="observed",None
                except GoalEvaluationError as exc:
                    state,reason="failed",str(exc) if str(exc) in FAILURES else "turn_failed"
            return db.execute("""UPDATE mission_remote_goal_attempts SET state=?,ended_at=?,reason=?,
                evaluation=?,evaluation_sha256=? WHERE mission_id=? AND state='claimed'""",
                (state,now,reason,encode(result) if result is not None else None,
                 digest(result) if result is not None else None,req["mission_id"])).rowcount==1

    def criterion_status(self,mission,owner,criterion):
        """Owner-scoped diagnostic. No raw model reasons or source in group."""
        if not mission or mission.get("owner_user_id")!=owner:
            return "Remote Goal Evaluation · criterion unavailable"
        with closing(self.store.journal._connect()) as db:
            self.store.journal._check_identity(db)
            row=read(db,mission["mission_id"])
            if (not row or not row["evaluation"]
                    or (mission.get("remote_goal") or {}).get("evaluation_sha256")!=row["evaluation_sha256"]):
                return "Remote Goal Evaluation · criterion unavailable"
            item=next((x for x in row["evaluation"]["criteria"]
                       if x["criterion_id"]==criterion),None)
            if not item:
                return "Remote Goal Evaluation · criterion unavailable"
            return "\n".join(["Remote Goal Evaluation · "+criterion+" · "+item["status"],
                "Evidence: "+", ".join(item["evidence_ids"]),
                "Evaluation: "+row["evaluation_sha256"],
                "Model rationale is retained in the local Host journal, not published to the group.",
                "Assessment only; no completion or execution authority."])

    def recover(self):
        with closing(self.store.journal._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            self.store.journal._check_identity(db)
            return db.execute("""UPDATE mission_remote_goal_attempts SET state='interrupted',
                reason='restart_after_claim',ended_at=? WHERE state='claimed'""",
                (int(self.store.clock()),)).rowcount
