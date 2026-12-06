"""Durable model receipts for existing shared review and goal operations.

No new GitHub publication, integration, test execution, or completion grant.
Remote evidence checks run outside the short local ControlState fence.
"""
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from cognitive_response_contract import bind_intent, decode_receipt, sha, require
from collaboration_cognitive_runtime import enabled, transaction
from collaboration_protocol import encode, decode
from cwa_decision_receipts import render_prompt
from gateway_isolation import isolated
from project_cognitive_runtime import install, fresh_exchange

PURPOSE_FILES = {
    "collaboration.peer_review": "peer_review.txt",
    "collaboration.shared_goal": "shared_goal_evidence.txt",
}


@dataclass(frozen=True)
class Scope:
    host: object
    lane: object
    generation: int
    owners: object
    candidate: tuple

    def _current(self, db):
        pid,plan,m,local,peer,sid,owner,deadline = self.candidate
        row=db.execute("""SELECT p.body,s.manifest,p.result,p.peer_result,d.id,d.owner,d.deadline,
                                  d.state,d.generation,s.ready
            FROM shared_plans p JOIN shared_sessions s ON s.id=p.shared_id
            JOIN dialogues d ON d.id=s.dialogue_id
            WHERE p.id=? AND p.state='accepted' AND p.seq=(
                SELECT MAX(q.seq) FROM shared_plans q WHERE q.shared_id=p.shared_id)""",(pid,)).fetchone()
        return bool(row and row[:7]==(encode(plan),encode(m),encode(local),encode(peer),sid,owner,deadline)
                    and row[7] in ("active","exhausted") and row[8]==self.generation and row[9]
                    and owner in self.owners and self.lane.clock()<deadline
                    and self.lane.clock()<m["deadline"] and m["thread"] in self.lane.store.threads)

    def _authorized(self,db):
        cfg=self.host.config
        return (enabled(self.host) and not isolated(self.host) and self.lane.durable
                and not self.host._shutdown.is_set()
                and getattr(cfg,"collaboration_cognition_enabled",False) is True
                and getattr(cfg,"collaboration_shared_work",False) is True
                and getattr(cfg,"collaboration_shared_integration",False) is True
                and self.candidate[6] in getattr(cfg,"mission_allowed_user_ids",())
                and self._current(db))

    def authorize(self):
        with transaction(self.lane) as db:
            require(self._authorized(db),"shared_cognition_stale")

    def attempt(self,purpose,kind):
        return self.candidate[0]+":"+kind

    def _source(self,db,purpose,kind,checkpoint):
        pid=self.candidate[0]
        if db.execute("SELECT state,body FROM shared_integration_ops WHERE plan_id=? AND kind=?",
                      (pid,kind)).fetchone()!=("claimed",None):
            return False
        if purpose=="collaboration.shared_goal":
            if db.execute("SELECT checkpoint,local_vote FROM shared_completion WHERE plan_id=?",
                          (pid,)).fetchone()!=(encode(checkpoint),None):
                return False
        return self._authorized(db)

    def saved(self,purpose,kind):
        with transaction(self.lane) as db:
            return db.execute("""SELECT 1 FROM project_cognitive_responses
                WHERE purpose=? AND attempt_id=? AND receipt IS NOT NULL""",
                (purpose,self.attempt(purpose,kind))).fetchone()==(1,)

    def exchange(self,purpose,kind,raw,prompt,path,client,forbidden_ids,*,new_claim,fresh,checkpoint=None):
        require(purpose in PURPOSE_FILES and enabled(self.host) and not isolated(self.host),
                "shared_cognition_route")
        require(new_claim or self.saved(purpose,kind),"shared_cognition_ambiguous")
        path=Path(path)
        def check():
            require(path.name==PURPOSE_FILES[purpose] and not path.is_symlink()
                    and path.stat().st_size==len(raw) and path.read_bytes()==raw,
                    "shared_cognition_attachment")
            require(fresh(),"shared_cognition_remote_changed")

        wire=render_prompt(prompt)
        snapshot=encode(dict(candidate=list(self.candidate),kind=kind,checkpoint=checkpoint,
                             evidence_sha256=sha(raw)))
        intent=bind_intent(attempt_id=self.attempt(purpose,kind),purpose=purpose,
            generation=self.generation,snapshot_bytes=snapshot,wire_prompt=wire,
            mode="fresh-persistent-high",max_chars=16000,max_bytes=16000)
        known=set(forbidden_ids)
        with transaction(self.lane,write=True) as db:
            install(db)
            # Reject previously observed formal/legacy model chats.
            known.update(r[0] for r in db.execute("SELECT conversation_id FROM dialogue_turns WHERE conversation_id IS NOT NULL"))
            for (body,) in db.execute("SELECT body FROM shared_integration_ops WHERE state='observed' AND body IS NOT NULL"):
                value=decode(body)
                if isinstance(value,dict) and isinstance(value.get("conversation_id"),str):
                    known.add(value["conversation_id"])
        ack,receipt=fresh_exchange(self.host,lambda **kw:transaction(self.lane,**kw),intent,known,wire,client,
            live=lambda db,_:self._source(db,purpose,kind,checkpoint),
            source=lambda db:self._source(db,purpose,kind,checkpoint),
            extra={"media":[path]},media_expected=True,check_media=check)
        decode_receipt(intent,ack,receipt,forbidden_ids=known)
        check()
        return SimpleNamespace(text=receipt.observation.raw,
            conversation=SimpleNamespace(conversation_id=receipt.observation.conversation_id))

    def settle(self,purpose,kind,body,*,fresh,checkpoint=None):
        # Remote check first, then short local atomic admission. Never hold
        # the control lock across a GitHub GET or POST.
        require(fresh(),"shared_cognition_remote_changed")
        def commit():
            with transaction(self.lane,write=True) as db:
                require(self._source(db,purpose,kind,checkpoint),"shared_cognition_stale")
                require(db.execute("""SELECT 1 FROM project_cognitive_responses
                    WHERE purpose=? AND attempt_id=? AND receipt IS NOT NULL""",
                    (purpose,self.attempt(purpose,kind))).fetchone()==(1,),"shared_cognition_missing")
                changed=db.execute("""UPDATE shared_integration_ops SET state='observed',body=?
                    WHERE plan_id=? AND kind=? AND state='claimed' AND body IS NULL""",
                    (encode(body),self.candidate[0],kind)).rowcount
                require(changed==1,"shared_cognition_settlement_conflict")
            return True
        require(self.host.control.admit(self.generation,commit) is True,"shared_cognition_stopped")


def scope(host,lane,generation,owners,candidate):
    if not enabled(host):
        return None
    require(lane.durable and not isolated(host),"shared_cognition_disabled")
    return Scope(host,lane,generation,owners,tuple(candidate))
