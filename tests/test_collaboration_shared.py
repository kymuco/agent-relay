"""NA-08.4 independent local admissions; no network or model."""
from pathlib import Path
import tempfile
import unittest

from collaboration_state import CollaborationStore
from collaboration_cognition import DialogueStore
from collaboration_protocol import ProtocolError,manifest_digest,message
from collaboration_shared import JoinPolicy,configure,start,admit,status


class SharedTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo="example/repo"
        self.thread=self.repo+"#42"
        self.now=1000
        root=Path(self.tmp.name)
        self.a=CollaborationStore(root/"a.db","ragna",["yuki"],[self.repo],threads=[self.thread])
        self.b=CollaborationStore(root/"b.db","yuki",["ragna"],[self.repo],threads=[self.thread])
        self.da=DialogueStore(self.a,clock=lambda:self.now)
        self.db=DialogueStore(self.b,clock=lambda:self.now)
        self.policy=JoinPolicy(2,60,8)
        configure(self.da,None,0,{1})
        configure(self.db,self.policy,0,{2})

    def offer(self,minutes=30,turns=6,origin=123):
        return start(self.da,"yuki",self.thread,minutes,turns,"Build shared plan",["Architecture"],
                     owner=1,generation=0,message_id=origin)

    def transfer(self,source,target):
        event,=source.pending()
        target.receive(event,thread=self.thread,github_created_at=self.now)
        source.mark_sent(event["event_id"])
        return event

    def join(self):
        m=self.offer()
        self.assertIsNone(self.da.claim(0))
        self.transfer(self.a,self.b)
        self.assertEqual(admit(self.db,self.policy,0,{2}),[m["mission_id"]])
        self.assertEqual(admit(self.db,self.policy,0,{2}),[])
        self.transfer(self.b,self.a)
        self.assertEqual(admit(self.da,None,0,{1}),[m["mission_id"]])
        return m

    def test_shared_first_turns(self):
        m=self.join()
        for d in (self.da,self.db):
            claim=d.claim(0,development_enabled=True)
            self.assertEqual(claim["trigger"],"shared_mission_started")
            self.assertEqual(claim["shared"]["manifest"],m)
            self.assertEqual(claim["shared"]["digest"],manifest_digest(m))
            self.assertNotIn("develop",claim["capabilities"])
            self.assertTrue(d.finish(claim,{"action":"reply","text":"Discuss plan"},conversation_id="fresh"))
            self.assertIsNone(d.claim(0))
        e=self.transfer(self.b,self.a)
        self.assertEqual(e["collaboration_id"],m["mission_id"])
        claim=self.da.claim(0)
        self.assertEqual(claim["trigger"],"peer_message")
        self.assertEqual(claim["event"],e)

    def test_auto_join_limits(self):
        self.offer(turns=9)
        self.transfer(self.a,self.b)
        self.assertEqual(admit(self.db,self.policy,0,{2}),[])
        self.assertEqual(status(self.db,0)[1],{"offer_limits_or_stale":1})
        self.assertEqual(admit(self.db,JoinPolicy(2,120,24),0,{2}),[])
        self.assertIsNone(self.db.claim(0))

    def test_restart_and_unrelated_message(self):
        m=self.join()
        claim=self.da.claim(0)
        self.da.finish(claim,{"action":"ignore","text":""},conversation_id="fresh")
        self.da=DialogueStore(self.a,clock=lambda:self.now)
        self.a.receive(message("yuki","ragna",self.repo,"Unrelated"),thread=self.thread,github_created_at=self.now)
        self.assertIsNone(self.da.claim(0))
        self.assertEqual(status(self.da,0)[0][0]["id"],m["mission_id"])

    def test_policy_generation_and_old_offer(self):
        self.offer()
        self.transfer(self.a,self.b)
        self.now+=10
        configure(self.db,self.policy,2,{2})
        self.assertEqual(admit(self.db,self.policy,2,{2}),[])
        self.assertIsNone(self.db.claim(2))

    def test_tampered_manifest(self):
        self.offer()
        event=self.a.pending()[0]
        event["payload"]["manifest"]["goal"]="changed"
        with self.assertRaises(ProtocolError):
            self.b.receive(event,thread=self.thread,github_created_at=self.now)

    def test_expired_offer_origin_replay(self):
        self.offer(minutes=1)
        self.transfer(self.a,self.b)
        self.now+=61
        self.assertEqual(admit(self.db,self.policy,0,{2}),[])
        with self.assertRaises(ProtocolError):
            self.offer()

    def test_disable_closes_joined_session(self):
        self.join()
        configure(self.db,None,0,{2})
        self.assertIsNone(self.db.claim(0))
        self.assertEqual(status(self.db,0)[0][0]["state"],"closed")
