"""NA-08.5: negotiated exact plan, independent native launch reservations."""
import tempfile
from pathlib import Path
import unittest
from collaboration_state import CollaborationStore
from collaboration_cognition import DialogueStore
from collaboration_shared import start,configure,admit as join,JoinPolicy
from collaboration_tasks import admit,claim_launch,validate_plan,valid_paths,origin_for
from collaboration_protocol import manifest_digest,ProtocolError


class SharedWorkTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now=1000
        self.repo="example/repo"
        self.thread=self.repo+"#1"
        root=Path(self.tmp.name)
        self.a=CollaborationStore(root/"a.db","ragna",["yuki"],[self.repo],threads=[self.thread])
        self.b=CollaborationStore(root/"b.db","yuki",["ragna"],[self.repo],threads=[self.thread])
        self.da=DialogueStore(self.a,clock=lambda:self.now)
        self.db=DialogueStore(self.b,clock=lambda:self.now)
        self.policy=JoinPolicy(2,60,12)
        configure(self.da,None,0,{1})
        configure(self.db,self.policy,0,{2})
        self.m=start(self.da,"yuki",self.thread,30,12,"Build two utilities",["Test both"],
                     owner=1,generation=0,message_id=123,work_paths=["a.py","b.py"])
        self.move(self.a,self.b)
        join(self.db,self.policy,0,{2})
        self.move(self.b,self.a)
        join(self.da,None,0,{1})
        self.tasks=[dict(agent="ragna",goal="Build A",criteria=["Test A"],paths=["a.py"]),
                    dict(agent="yuki",goal="Build B",criteria=["Test B"],paths=["b.py"])]

    def move(self,a,b):
        event,=a.pending()
        b.receive(event,thread=self.thread,github_created_at=self.now)
        a.mark_sent(event["event_id"])
        return event

    def propose(self):
        claim=self.da.claim(0,shared_work_enabled=True)
        self.assertIn("propose_task",claim["capabilities"])
        self.da.finish(claim,{"action":"propose_task","tasks":self.tasks},conversation_id="a1")
        e=self.move(self.a,self.b)
        admit(self.db,0,{2})
        return e["payload"]

    def test_accept_exact_plan_then_launch_each_once(self):
        p=self.propose()
        claim=self.db.claim(0,shared_work_enabled=True)
        self.assertIn("accept_task",claim["capabilities"])
        self.db.finish(claim,{"action":"accept_task","plan_id":p["plan_id"],
                             "plan_sha256":p["plan_sha256"]},conversation_id="b1")
        self.assertIsNone(claim_launch(self.db,0,{2}))
        self.assertIsNone(claim_launch(self.da,0,{1}))
        self.move(self.b,self.a)
        admit(self.da,0,{1})
        for d,owner,path in ((self.da,1,"a.py"),(self.db,2,"b.py")):
            task=claim_launch(d,0,{owner})
            self.assertEqual(task["origin"]["paths"],[path])
            self.assertEqual(task["origin"]["manifest_sha256"],manifest_digest(self.m))
            self.assertIsNone(claim_launch(d,0,{owner}))

    def test_wrong_digest_and_overlap(self):
        p=self.propose()
        claim=self.db.claim(0,shared_work_enabled=True)
        self.db.finish(claim,{"action":"accept_task","plan_id":p["plan_id"],
                             "plan_sha256":"0"*64},conversation_id="b1")
        self.assertEqual(self.b.pending(),[])
        self.assertIsNone(claim_launch(self.db,0,{2}))
        self.tasks[1]["paths"]=["A.py"]
        with self.assertRaises(ProtocolError):
            validate_plan({"plan_id":"a"*32,"tasks":self.tasks})
        self.assertFalse(valid_paths(["x","x/y"]))

    def test_discussion_policy_does_not_advertise_work(self):
        claim=self.da.claim(0)
        self.assertNotIn("propose_task",claim["capabilities"])
        self.assertIsNone(claim_launch(self.da,0,{1}))
