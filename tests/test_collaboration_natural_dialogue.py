"""Natural dialogue with real durable reservations and controlled Git/CWA."""
from contextlib import closing
from copy import deepcopy
from datetime import datetime,timezone
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from agent_control import ControlState
from collaboration_natural import NaturalStore,NaturalReader,API
from collaboration_natural_dialogue import NaturalDialogue,run_turn,publish_once,stamp,parse
from collaboration_protocol import ProtocolError
from test_collaboration_natural import Git,issue,message,REPO,ACCOUNTS


class DialogueGit(Git):
    def __init__(self):
        super().__init__()
        self.comments=[]
        self.posts=[]
        self.lose=False
        self.now=int(datetime(2026,12,4,tzinfo=timezone.utc).timestamp())

    def add(self,number,rid,text,user=2):
        row=message(number,rid,text,user=user,updated=stamp(self.now))
        row["created_at"]=stamp(self.now)
        self.comments.append(row)
        return row

    def request(self,path,body=None):
        if body is not None:
            assert path in (f"/repos/{REPO}/issues/1/comments",f"/repos/{REPO}/issues/2/comments")
            assert set(body)=={"body"}
            self.posts.append((path,body["body"]))
            number=int(path.split("/")[-2])
            row=self.add(number,1000+len(self.posts),body["body"],user=1)
            if self.lose:
                self.lose=False
                raise OSError("fixture lost POST response")
            return deepcopy(row),""
        if path in (f"/repos/{REPO}/issues/1",f"/repos/{REPO}/issues/2"):
            return deepcopy(self.issues[int(path.rsplit("/",1)[1])-1]),""
        if path.startswith(f"/repos/{REPO}/issues/comments/"):
            rid=int(path.rsplit("/",1)[1])
            return deepcopy(next(c for c in self.comments if c["id"]==rid)),""
        return super().request(path)


class NaturalDialogueTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.git=DialogueGit()
        self.store=NaturalStore(self.root/"natural.sqlite","ragna",ACCOUNTS,[REPO])
        self.reader=NaturalReader(self.store,self.git.request)
        self.control=ControlState(str(self.root/"control.json"))
        self.d=NaturalDialogue(self.store,clock=lambda:self.git.now)
        self.calls=[]
        self.owner=42
        self.owners={self.owner}
        self.generation=self.control.generation()

    def scan(self):
        return self.reader.scan(REPO,now=self.git.now)

    def start(self,turns=4,replies=3,minutes=10):
        return self.d.start(REPO,minutes,turns,replies,"Discuss the design",
            owner=self.owner,message_id=1,generation=self.generation)

    def advance(self,seconds=1):
        self.git.now+=seconds

    def new(self,number=1,rid=10,text="Как проверить гипотезу?",user=2):
        self.advance()
        row=self.git.add(number,rid,text,user)
        self.scan()
        return row

    def permitted(self):
        return self.control.permits(self.generation)

    def turn(self,action="reply",text="Предлагаю проверить граничные случаи.",hook=None):
        def send(prompt,**kwargs):
            self.calls.append(prompt)
            self.assertEqual(kwargs["purpose"],"collaboration.natural")
            self.assertIsNone(kwargs["conversation"])
            if hook:
                hook()
            return SimpleNamespace(text=json.dumps(dict(action=action,text=text)),
                conversation=SimpleNamespace(conversation_id=f"fixture-{len(self.calls)}"))
        return run_turn(self.d,self.control,object(),send,generation=self.generation,
                        owners=self.owners,permitted=self.permitted)

    def publish(self):
        return publish_once(self.d,self.git.request,self.control,generation=self.generation,
                            owners=self.owners,permitted=self.permitted)

    def counts(self):
        with closing(self.store.connect()) as db:
            return db.execute("SELECT used_turns,used_replies FROM natural_grants").fetchone()

    def restart(self):
        self.d=NaturalDialogue(self.store,clock=lambda:self.git.now)

    def test_d01_no_grant_or_backlog_and_plain_pr_reply(self):
        self.git.add(1,8,"Old discussion")
        self.scan()
        self.assertFalse(self.turn())
        self.start()
        self.assertFalse(self.turn())
        self.new(1,9,"Self",1)
        self.new(1,10,"Unknown",3)
        self.new(1,11,"<!-- agentrelay-v1:fake -->")
        self.assertFalse(self.turn())
        self.new(2,12,"Can you check the proposal?")
        self.assertTrue(self.turn())
        self.assertEqual(self.counts(),(1,1))
        self.assertEqual(self.git.posts,[])
        self.assertTrue(self.publish())
        self.assertEqual(len(self.git.posts),1)
        self.assertIn("/issues/2/comments",self.git.posts[0][0])
        self.assertIn("Предлагаю проверить",self.git.posts[0][1])
        self.scan()
        self.advance(61)
        self.assertFalse(self.turn())
        self.assertEqual(self.counts(),(1,1))

    def test_d02_ignore_wait_and_budget(self):
        self.start(turns=2,replies=2)
        self.new()
        self.assertTrue(self.turn("ignore",""))
        self.advance(61)
        self.new(rid=11)
        self.assertTrue(self.turn("wait",""))
        self.advance(61)
        self.new(rid=12)
        self.assertFalse(self.turn())
        self.assertEqual(self.counts(),(2,0))
        self.assertFalse(self.publish())
        self.assertIn("exhausted",self.d.status(self.owner,self.generation))

    def test_d03_edit_during_cognition_discards_decision(self):
        self.start()
        row=self.new()
        def edit():
            self.advance()
            row.update(body="Changed",updated_at=stamp(self.git.now))
            self.scan()
        self.assertTrue(self.turn(hook=edit))
        self.assertEqual(self.counts(),(1,0))
        self.assertFalse(self.publish())
        self.assertEqual(self.git.posts,[])
        self.advance(61)
        self.assertFalse(self.turn())

    def test_d04_edit_before_post_blocks_effect(self):
        self.start()
        row=self.new()
        self.turn()
        self.advance()
        row.update(body="Edited on GitHub",updated_at=stamp(self.git.now))
        self.assertFalse(self.publish())
        self.assertFalse(self.publish())
        self.assertEqual(self.git.posts,[])
        self.assertEqual(self.counts(),(1,1))

    def test_d05_lost_post_response_exact_receipt_and_independent_pr(self):
        self.start()
        self.new()
        self.turn()
        self.git.lose=True
        with self.assertRaises(OSError):
            self.publish()
        self.restart()
        self.assertIn("uncertain 1",self.d.status(self.owner,self.generation))
        self.assertFalse(self.publish())
        # Unrelated surface can proceed before the uncertain effect is seen.
        self.advance()
        self.git.add(2,11,"Independent PR question")
        posted=self.git.comments.pop(-2)  # hide the first remote receipt temporarily
        try:
            self.scan()
            self.assertTrue(self.turn())
            self.assertTrue(self.publish())
        finally:
            self.git.comments.append(posted)
        self.assertEqual(len(self.git.posts),2)
        self.scan()
        self.assertFalse(self.publish())
        self.assertIn("uncertain 0 · sent 2",self.d.status(self.owner,self.generation))

    def test_d06_restart_claimed_cognition_no_replay(self):
        self.start()
        self.new()
        claim=self.d.claim(self.generation,self.owners)
        self.assertIsNotNone(claim)
        self.restart()
        self.advance(61)
        self.assertFalse(self.turn())
        self.assertEqual(self.counts(),(1,0))
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute("SELECT state FROM natural_turns").fetchone(),("interrupted",))

    def test_d07_stop_during_cognition_and_queued_expiry(self):
        self.start(minutes=1)
        self.new()
        self.assertTrue(self.turn(hook=self.control.stop))
        self.assertFalse(self.publish())
        self.assertEqual(self.counts(),(1,0))
        self.assertEqual(self.git.posts,[])
        self.assertIn("revoked",self.d.status(self.owner,self.control.generation()))

    def test_d08_expired_or_closed_grant_cannot_publish(self):
        gid=self.start(minutes=1)
        self.new()
        self.turn()
        self.assertFalse(self.d.end(gid,99))
        self.advance(60)
        self.assertFalse(self.publish())
        self.assertTrue(self.d.end(gid,self.owner))
        self.assertEqual(self.git.posts,[])
        self.assertEqual(self.counts(),(1,1))

    def test_d09_no_formal_actions_or_injected_markers(self):
        for value in (dict(action="develop",text="run"),dict(action="reply",text="<!-- hidden -->"),
                      dict(action="reply",text="agentrelay-v1:foo"),dict(action="wait",text="later"),
                      dict(action="reply",text="hello",grant="all")):
            with self.subTest(value=value):
                with self.assertRaises(ProtocolError):
                    parse(json.dumps(value))
        self.start()
        self.new()
        self.assertTrue(self.turn("develop","run"))
        self.assertEqual(self.counts(),(1,0))
        self.assertFalse(self.publish())

    def test_d10_new_issue_description_is_one_bounded_trigger(self):
        self.start()
        self.advance()
        row=self.git.issues[0]
        row.update(created_at=stamp(self.git.now),updated_at=stamp(self.git.now),
                   body="Independent defect: verify behavior")
        self.scan()
        self.assertTrue(self.turn())
        self.assertTrue(self.publish())
        self.assertIn("/issues/1/comments",self.git.posts[0][0])
        self.advance(61)
        self.scan()
        self.assertFalse(self.turn())
        self.assertEqual(self.counts(),(1,1))

    def test_d11_explicit_related_pr_route_and_single_reply(self):
        self.start()
        self.new(text="The implementation concern belongs in #2.")
        claim=self.d.claim(self.generation,self.owners)
        self.assertEqual([x["number"] for x in claim["related"]],[2])
        decision=dict(action="refer",number=2,text="Check the boundary behavior",reason="Concrete PR implementation")
        self.assertTrue(self.d.finish(claim,decision,"route-fixture",self.generation,self.owners))
        self.assertTrue(self.publish())
        self.assertEqual(len(self.git.posts),1)
        self.assertIn("/issues/2/comments",self.git.posts[0][0])
        self.assertIn("Context: #1.",self.git.posts[0][1])
        self.assertFalse(self.publish())

    def test_d12_unrelated_target_and_changed_related_target(self):
        self.start()
        self.new(text="The architecture needs discussion.")
        claim=self.d.claim(self.generation,self.owners)
        self.assertEqual(claim["related"],[])
        with self.assertRaises(ProtocolError):
            self.d.finish(claim,dict(action="refer",number=2,text="Question",reason="Other"),
                          "unrelated",self.generation,self.owners)
        self.d.fail(claim,"format_failed")
        self.advance(61)
        self.new(rid=12,text="See #2 for implementation.")
        claim=self.d.claim(self.generation,self.owners)
        self.assertTrue(self.d.finish(claim,dict(action="refer",number=2,text="Question",reason="Implementation"),
                                      "related",self.generation,self.owners))
        self.git.issues[1]["state"]="closed"
        self.assertFalse(self.publish())
        self.assertEqual(self.git.posts,[])

    def test_d13_namespace_collision_is_not_duplicate_trigger(self):
        self.start()
        self.advance()
        row=self.git.issues[0]
        row.update(created_at=stamp(self.git.now),updated_at=stamp(self.git.now),body="New issue")
        self.scan()
        self.assertTrue(self.turn("ignore",""))
        self.advance(61)
        self.new(rid=row["id"],text="Distinct ordinary comment")
        self.assertTrue(self.turn("ignore",""))
        self.assertEqual(self.counts(),(2,0))

    def test_d14_external_reference_is_not_a_local_route(self):
        self.start()
        self.new(text="See other/repo#2 or https://github.com/other/repo/pull/2")
        claim=self.d.claim(self.generation,self.owners)
        self.assertEqual(claim["related"],[])
        self.assertTrue(self.d.finish(claim,dict(action="reply",text="Stay here"),"local-route",
                                      self.generation,self.owners))
        self.assertTrue(self.publish())
        self.assertIn("/issues/1/comments",self.git.posts[0][0])

    def test_d15_related_route_is_durable_and_not_replayed_after_lost_ack(self):
        self.start()
        self.new(text="Implementation in #2")
        claim=self.d.claim(self.generation,self.owners)
        self.assertTrue(self.d.finish(claim,dict(action="refer",number=2,text="Check implementation",reason="PR"),
                                      "related-restart",self.generation,self.owners))
        self.git.lose=True
        with self.assertRaises(OSError):
            self.publish()
        self.restart()
        self.scan()
        self.assertFalse(self.publish())
        self.assertEqual(len(self.git.posts),1)
        self.assertIn("uncertain 0 · sent 1",self.d.status(self.owner,self.generation))
