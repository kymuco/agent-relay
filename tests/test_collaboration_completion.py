"""NA-08.7: strict assessment, exact shared vote binding and durable agreement."""
from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from collaboration_state import CollaborationStore
from collaboration_cognition import DialogueStore
from collaboration_shared import start,configure,admit,JoinPolicy
from collaboration_completion import (parse_assessment,pass_tests,save_local,accept_peer,complete,
    event,vote_matches)
from collaboration_protocol import ProtocolError,encode,manifest_digest
from test_execution_evidence import normalize_rows


class CompletionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now=1000
        root=Path(self.tmp.name)
        self.repo="example/repo"
        self.thread=self.repo+"#1"
        self.a=CollaborationStore(root/"a.db","ragna",["yuki"],[self.repo],threads=[self.thread])
        self.b=CollaborationStore(root/"b.db","yuki",["ragna"],[self.repo],threads=[self.thread])
        self.da=DialogueStore(self.a,clock=lambda:self.now)
        self.db=DialogueStore(self.b,clock=lambda:self.now)
        self.policy=JoinPolicy(2,60,12)
        configure(self.da,None,0,{1})
        configure(self.db,self.policy,0,{2})
        self.m=start(self.da,"yuki",self.thread,30,12,"Build","Tests; docs".split("; "),
            owner=1,generation=0,message_id=123,work_paths=["a.py","b.py"],
            base={"ref":"refs/heads/main","sha":"a"*40})
        self.move(self.a,self.b)
        admit(self.db,self.policy,0,{2})
        self.move(self.b,self.a)
        admit(self.da,None,0,{1})
        self.pid="b"*32
        self.cp=dict(repository=self.repo,thread=self.thread,manifest_sha256=manifest_digest(self.m),
            plan_id=self.pid,plan_sha256="c"*64,head_sha="d"*40,shared_id=self.m["mission_id"])
        self.sids={}
        for store in (self.a,self.b):
            with closing(store.connect()) as db,db:
                self.sids[store.agent]=db.execute("SELECT dialogue_id FROM shared_sessions").fetchone()[0]
                db.execute("INSERT INTO shared_completion(plan_id,state,head,checkpoint) VALUES (?,'verifying',?,?)",
                    (self.pid,self.cp["head_sha"],encode(self.cp)))

    def move(self,a,b):
        e,=a.pending()
        b.receive(e,thread=self.thread,github_created_at=self.now)
        a.mark_sent(e["event_id"])
        return e

    def vote(self,verdict="approve"):
        return {**{k:self.cp[k] for k in ("repository","thread","manifest_sha256","plan_id","plan_sha256","head_sha")},
            "checkpoint_sha256":manifest_digest(self.cp),"evidence_sha256":"e"*64,
            "criteria":[dict(criterion_id=f"C{i:02d}",status="satisfied" if verdict=="approve" else "unknown",
                             reason="Evidence") for i in (1,2)],"verdict":verdict,"tests_run":2}

    def save(self,d,v):
        save_local(d,self.pid,self.m,self.cp,v,generation=0,sid=self.sids[d.store.agent])

    def receive(self,d):
        accept_peer(d,self.pid,self.m,self.cp,generation=0,sid=self.sids[d.store.agent])

    def finish(self,d):
        return complete(d,self.pid,self.m,self.cp,generation=0,sid=self.sids[d.store.agent])

    def test_two_votes_same_completion(self):
        self.save(self.da,self.vote())
        self.save(self.db,{**self.vote(),"evidence_sha256":"f"*64})
        self.assertIsNone(self.finish(self.da))
        self.move(self.a,self.b)
        self.receive(self.db)
        self.assertIsNone(self.finish(self.db)) # local vote not sent
        self.move(self.b,self.a)
        self.receive(self.da)
        a,b=self.finish(self.da),self.finish(self.db)
        self.assertEqual(a,b)
        self.assertFalse(a["merge_authorized"])
        self.assertIsNone(self.finish(self.da))

    def test_negative_vote_blocks(self):
        self.save(self.da,self.vote())
        self.save(self.db,self.vote("blocked"))
        self.move(self.a,self.b)
        self.move(self.b,self.a)
        self.receive(self.da)
        self.receive(self.db)
        self.assertIsNone(self.finish(self.da))
        self.assertIsNone(self.finish(self.db))
        with closing(self.a.connect()) as db:
            self.assertEqual(db.execute("SELECT state FROM shared_completion").fetchone(),("blocked",))

    def test_wrong_checkpoint_and_assessment(self):
        v=self.vote()
        v["head_sha"]="1"*40
        self.assertFalse(vote_matches(v,self.cp,self.m))
        self.b.receive(event(self.m,"ragna",v),thread=self.thread,github_created_at=self.now)
        self.receive(self.db)
        with closing(self.b.connect()) as db:
            self.assertEqual(db.execute("SELECT peer_vote FROM shared_completion").fetchone(),(None,))
        with self.assertRaises(ProtocolError):
            parse_assessment('{"criteria":[{"criterion_id":"C02","status":"satisfied","reason":"ok"}]}',1)

    def test_structured_tests_skip_not_pass(self):
        e=dict(commit_sha=self.cp["head_sha"],workspace_id="workspace",preset="unittest",
               status="passed",exit_code=0,tests_run=2)
        rows=[dict(test_id="test_a",outcome="passed"),dict(test_id="test_b",outcome="passed")]
        self.assertTrue(pass_tests({**e,"test_details":normalize_rows(rows,e)},e["commit_sha"]))
        rows[1]["outcome"]="skipped"
        self.assertFalse(pass_tests({**e,"test_details":normalize_rows(rows,e)},e["commit_sha"]))
        self.assertFalse(pass_tests(e,e["commit_sha"]))
