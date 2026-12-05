"""Production GitHub adapter with controlled GitHub/CWA observations."""
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from agent_control import ControlState
from collaboration_natural import NaturalStore,NaturalReader
from collaboration_commitments import SCHEMA
from collaboration_commitment_github import GitHubNegotiation
from collaboration_natural_dialogue import dynamic_claimed
from collaboration_protocol import new_id,ProtocolError
from test_collaboration_natural import issue, message, REPO, ACCOUNTS


class Remote:
    def __init__(self):
        self.issues=[issue(1),issue(2,True)]
        self.comments=[message(2,10,"Existing implementation discussion",user=2)]
        self.posts=[]
        self.lose=False
        self.incomplete=False

    def request(self,account,path,body=None):
        if body is not None:
            assert path in (f"/repos/{REPO}/issues/1/comments",f"/repos/{REPO}/issues/2/comments")
            row=message(int(path.split("/")[-2]),1000+len(self.posts),body["body"],user=account)
            self.posts.append(deepcopy(row))
            self.comments.append(row)
            if self.lose:
                self.lose=False
                raise OSError("lost response")
            return deepcopy(row),""
        if path=="/user":
            return {"id":account},""
        if path==f"/repos/{REPO}":
            return {"id":99,"full_name":REPO},""
        if path.startswith(f"/repos/{REPO}/issues/comments?"):
            return deepcopy(self.comments),""
        if path.startswith(f"/repos/{REPO}/issues?"):
            return deepcopy(self.issues),""
        for i in (1,2):
            root=f"/repos/{REPO}/issues/{i}"
            if path==root:
                return deepcopy(self.issues[i-1]),""
            if path.startswith(root+"/comments?"):
                if self.incomplete:
                    return [],'<ignored>; rel="next"'
                return [deepcopy(x) for x in self.comments if x["issue_url"].endswith(f"/{i}")],""
        raise AssertionError("unexpected path "+path)


class GitHubNegotiationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.remote=Remote()
        self.now=1000
        self.control=ControlState(str(self.root/"control.json"))
        self.gen=self.control.generation()
        self.owners={42}
        self.m=dict(schema=SCHEMA,id=new_id(),repository=REPO,repository_id=99,
            participants=sorted(ACCOUNTS),goal="Improve stability",criteria=["Evidence supports outcome"],
            paths=["a.py"],created_at=1000,deadline=2000,max_commitments=6,max_events=30)
        self.a=self.node("ragna")
        self.b=self.node("silverwolf")
        self.calls=[]
        for n in (self.a,self.b):
            n.register(self.m,[1,2],4,owner=42,generation=self.gen)

    def node(self,actor,legacy=()):
        store=NaturalStore(self.root/(actor+".sqlite"),actor,ACCOUNTS,[REPO])
        request=lambda path,body=None:self.remote.request(ACCOUNTS[actor],path,body)
        NaturalReader(store,request).scan(REPO,now=self.now)
        return GitHubNegotiation(store,request,clock=lambda:self.now,legacy_routes=legacy)

    def tick(self,n,decision=None):
        self.now+=31
        def send(prompt,**kwargs):
            self.calls.append(prompt)
            if decision is None:
                raise AssertionError("unexpected model")
            data=json.loads(prompt.split("Data JSON:\n",1)[1])
            value=decision(data) if callable(decision) else decision
            return SimpleNamespace(text=json.dumps(value),
                conversation=SimpleNamespace(conversation_id=f"fixture-{len(self.calls)}"))
        return n.tick(self.control,object(),send,generation=self.gen,owners=self.owners,
                      permitted=lambda:self.control.permits(self.gen))

    def offer(self,data):
        self.assertEqual(data["context"]["2"]["kind"],"pr")
        self.assertIn("Existing implementation discussion",str(data["context"]["2"]["comments"]))
        return dict(action="offer",number=2,text="Could you inspect the implementation?",
            offer=dict(performer="silverwolf",mode="review",goal="Review boundary behavior",
                       criteria=["Report limitations"],paths=[],dependencies=[],deadline=1900,supersedes=None))

    def accept(self,data):
        a=data["actions"][0]
        return dict(action="accept",number=a["number"],text="I can review this PR.",
                    commitment_id=a["commitment_id"],payload={})

    def view(self,n):
        return n.neg.ledger.view(self.m["id"],owner=42,generation=self.gen)

    def test_g01_production_adapter_two_independent_replicas(self):
        self.assertTrue(self.tick(self.a,self.offer))
        self.assertEqual(self.view(self.a)["commitments"],[])
        self.assertTrue(self.tick(self.a))
        self.assertEqual(len(self.remote.posts),1)
        self.assertTrue(self.tick(self.b,self.accept))
        self.assertTrue(self.tick(self.b))
        self.assertTrue(self.tick(self.a,{"action":"wait"}))
        self.assertEqual(self.view(self.a),self.view(self.b))
        self.assertEqual(self.view(self.a)["commitments"][0]["state"],"accepted")
        self.assertFalse(self.view(self.a)["execution_authorized"])
        self.assertEqual(len(self.remote.posts),2)
        self.assertTrue(all(x["issue_url"].endswith("/2") for x in self.remote.posts))
        self.assertFalse(self.tick(self.a))

    def test_g02_lost_response_restart_exact_receipt_and_barrier(self):
        self.tick(self.a,self.offer)
        self.remote.lose=True
        with self.assertRaises(OSError):
            self.tick(self.a)
        with closing(self.a.store.connect()) as db:
            self.assertTrue(dynamic_claimed(db,REPO,2))
            self.assertFalse(dynamic_claimed(db,REPO,1))
        self.a=self.node("ragna")
        self.assertFalse(self.tick(self.a))
        self.assertEqual(len(self.remote.posts),1)
        self.assertEqual(self.view(self.a)["commitments"][0]["state"],"offered")
        with closing(self.a.store.connect()) as db:
            self.assertFalse(dynamic_claimed(db,REPO,2))

    def test_g03_incomplete_route_and_legacy_route_denied(self):
        self.remote.incomplete=True
        self.assertFalse(self.tick(self.a))
        self.assertEqual(self.calls,[])
        self.assertIn("incomplete",self.a.status(42,self.gen))
        self.remote.incomplete=False
        self.assertTrue(self.tick(self.a,self.offer))
        self.a.legacy_routes={f"{REPO}#2"}
        self.assertFalse(self.tick(self.a))
        self.assertEqual(self.remote.posts,[])
        with self.assertRaisesRegex(ProtocolError,"dynamic_legacy_route"):
            self.a.register(self.m,[2],4,owner=42,generation=self.gen)

    def test_g04_changed_history_discards_queued_publication(self):
        self.tick(self.a,self.offer)
        self.remote.comments[0]["body"]="Edited discussion"
        self.assertFalse(self.tick(self.a))
        self.assertEqual(self.remote.posts,[])
        with closing(self.a.store.connect()) as db:
            self.assertEqual(db.execute("SELECT state FROM dynamic_outbox").fetchone(),("discarded",))

    def test_g05_edited_formal_receipt_blocks_route_not_rewrites_history(self):
        self.tick(self.a,self.offer)
        self.tick(self.a)
        self.remote.comments[-1]["body"]="Marker removed"
        self.assertFalse(self.tick(self.a))
        self.assertEqual(self.view(self.a)["commitments"][0]["state"],"offered")
        self.assertIn("unresolved_events",self.a.status(42,self.gen))
        self.assertEqual(len(self.remote.posts),1)

    def test_g06_stop_disallows_reserved_effect_and_new_turn(self):
        self.tick(self.a,self.offer)
        self.control.stop()
        self.assertFalse(self.tick(self.a))
        self.assertEqual(self.remote.posts,[])
        self.assertEqual(self.view(self.a)["commitments"],[])

    def prepare(self):
        self.tick(self.a,self.offer)
        return self.a.neg.reserve(self.gen,self.owners,verified={(99,2)},tracked=True)

    def test_g07_pre_send_crash_requeues_exact_event_once(self):
        p=self.prepare()
        self.assertIsNotNone(p)
        self.a=self.node("ragna")
        self.assertIn("prepared 1",self.a.status(42,self.gen))
        self.assertTrue(self.tick(self.a))
        self.assertEqual(len(self.remote.posts),1)
        self.assertEqual(self.remote.posts[0]["body"],p["body"])
        self.assertFalse(self.a.neg.begin_dispatch(p,self.gen,self.owners))
        self.assertFalse(self.tick(self.a))
        with closing(self.a.store.connect()) as db:
            self.assertEqual(db.execute("SELECT used FROM dynamic_negotiation").fetchone(),(1,))
            self.assertEqual(db.execute("SELECT state FROM dynamic_outbox").fetchone(),("sent",))

    def test_g08_submitted_but_absent_is_never_reposted(self):
        p=self.prepare()
        self.assertTrue(self.a.neg.begin_dispatch(p,self.gen,self.owners))
        self.assertFalse(self.a.neg.begin_dispatch(p,self.gen,self.owners))
        self.a=self.node("ragna")
        self.assertFalse(self.tick(self.a))
        self.assertEqual(self.remote.posts,[])
        self.assertIn("uncertain 1",self.a.status(42,self.gen))
        with closing(self.a.store.connect()) as db:
            self.assertEqual(db.execute("SELECT state FROM dynamic_outbox").fetchone(),("claimed",))

    def test_g09_prepared_history_change_and_stale_attempt(self):
        p=self.prepare()
        self.assertEqual(self.a.neg.recover_prepared(self.gen,self.owners),1)
        q=self.a.neg.reserve(self.gen,self.owners,verified={(99,2)},tracked=True)
        self.assertNotEqual(p["dispatch_id"],q["dispatch_id"])
        self.assertFalse(self.a.neg.begin_dispatch(p,self.gen,self.owners))
        self.remote.comments[0]["body"]="Different context"
        self.a=self.node("ragna")
        self.assertFalse(self.tick(self.a))
        self.assertEqual(self.remote.posts,[])
        with closing(self.a.store.connect()) as db:
            self.assertEqual(db.execute("SELECT state FROM dynamic_outbox").fetchone(),("discarded",))

    def test_g10_revoked_prepared_and_receipt_before_dispatch(self):
        p=self.prepare()
        with self.assertRaisesRegex(ProtocolError,"dynamic_receipt_before_dispatch"):
            self.a.neg.observe(p["body"],author_id=ACCOUNTS["ragna"],repository=REPO,
                repository_id=99,number=2,remote_id=999,generation=self.gen,owners=self.owners)
        self.control.stop()
        self.control.resume()
        self.gen=self.control.generation()
        self.assertFalse(self.tick(self.a))
        self.assertEqual(self.remote.posts,[])
        with closing(self.a.store.connect()) as db:
            self.assertEqual(db.execute("SELECT state FROM dynamic_outbox").fetchone(),("discarded",))

    def test_g11_interrupted_turn_one_new_paid_attempt(self):
        self.a.scan(self.control,generation=self.gen,owners=self.owners,permitted=lambda:True)
        q=self.a.neg.claim(self.gen,self.owners)
        self.assertIsNotNone(q)
        self.a=self.node("ragna")
        self.a.scan(self.control,generation=self.gen,owners=self.owners,permitted=lambda:True)
        retry=self.a.neg.claim(self.gen,self.owners)
        self.assertEqual(retry["trigger"],"recovery:"+q["id"])
        self.assertFalse(self.a.neg.finish(q,{"action":"wait"},"late",self.gen,self.owners))
        self.a=self.node("ragna")
        self.assertFalse(self.tick(self.a))
        with closing(self.a.store.connect()) as db:
            self.assertEqual(db.execute("SELECT used FROM dynamic_negotiation").fetchone(),(2,))
        self.assertEqual(self.remote.posts,[])

    def test_sec02f8_format_retry_after_restart_uses_fresh_route(self):
        self.assertTrue(self.tick(self.a,lambda _:None))
        self.a=self.node("ragna")
        self.assertTrue(self.tick(self.a,self.offer))
        self.assertIn("Previous response failed",self.calls[-1])
        self.assertEqual(self.remote.posts,[])
        self.assertTrue(self.tick(self.a))
        self.assertEqual(len(self.remote.posts),1)
        self.assertIn("format recovery 1/2",self.a.status(42,self.gen))
        with closing(self.a.store.connect()) as db:
            self.assertEqual(db.execute("SELECT used FROM dynamic_negotiation").fetchone(),(2,))

    def test_sec02f8_changed_route_context_denies_format_retry(self):
        self.assertTrue(self.tick(self.a,lambda _:None))
        self.remote.comments[0]["body"]="Materially changed discussion"
        self.a=self.node("ragna")
        self.assertFalse(self.tick(self.a))
        self.assertEqual(self.remote.posts,[])
        with closing(self.a.store.connect()) as db:
            self.assertEqual(db.execute("SELECT used FROM dynamic_negotiation").fetchone(),(1,))

    def test_g12_interrupted_turn_changed_context_is_not_retried(self):
        self.a.scan(self.control,generation=self.gen,owners=self.owners,permitted=lambda:True)
        self.assertIsNotNone(self.a.neg.claim(self.gen,self.owners))
        self.remote.comments[0]["body"]="New information"
        self.a=self.node("ragna")
        self.assertFalse(self.tick(self.a))
        with closing(self.a.store.connect()) as db:
            self.assertEqual(db.execute("SELECT used FROM dynamic_negotiation").fetchone(),(1,))
        self.assertEqual(self.remote.posts,[])


    def test_g13_expired_accepted_commitment_cleanup_after_peer_returns(self):
        self.tick(self.a,self.offer)
        self.tick(self.a)
        self.tick(self.b,self.accept)
        self.tick(self.b)
        self.tick(self.a,{"action":"wait"})
        self.now=1900
        self.b=self.node("silverwolf")
        def cleanup(data):
            self.assertEqual(len(data["expired_unresolved"]),1)
            action=data["actions"][0]
            self.assertEqual(action["kinds"],["release_request"])
            return dict(action="release_request",number=action["number"],text="Cannot proceed",
                commitment_id=action["commitment_id"],payload={"reason":"Deadline elapsed"})
        self.assertTrue(self.tick(self.b,cleanup))
        self.assertTrue(self.tick(self.b))
        def acknowledge(data):
            action=data["actions"][0]
            self.assertEqual(action["kinds"],["release_ack"])
            return dict(action="release_ack",number=action["number"],text="Agreed release",
                commitment_id=action["commitment_id"],payload={})
        self.assertTrue(self.tick(self.a,acknowledge))
        # Parent deadline is 2000, and fixture ticks add 31 seconds;
        # use a same-time permitted scan/reservation for the final receipt.
        self.a.next_poll=0
        self.now=1993
        self.assertTrue(self.a.tick(self.control,object(),lambda *a,**k:self.fail("unexpected model"),
            generation=self.gen,owners=self.owners,permitted=lambda:True))
        self.assertEqual(self.view(self.a)["commitments"][0]["state"],"released")
        self.b.scan(self.control,generation=self.gen,owners=self.owners,permitted=lambda:True)
        self.assertEqual(self.view(self.a),self.view(self.b))
        self.assertEqual(len(self.remote.posts),4)

    def test_g14_expiry_wake_is_one_shot_without_new_peer_event(self):
        self.tick(self.a,self.offer)
        self.tick(self.a)
        self.tick(self.b,self.accept)
        self.tick(self.b)
        self.now=1900
        def wait(data):
            self.assertEqual(data["actions"][0]["kinds"],["release_request"])
            return {"action":"wait"}
        self.assertTrue(self.tick(self.b,wait))
        self.assertFalse(self.tick(self.b))
        with closing(self.b.store.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM dynamic_turns WHERE trigger LIKE 'expiry:%'").fetchone(),(1,))
        self.assertEqual(len(self.remote.posts),2)
