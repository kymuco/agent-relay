"""Durable attention across independent dynamic contexts; controlled GitHub I/O."""
from contextlib import closing
from copy import deepcopy
import unittest

from collaboration_attention import select
from collaboration_commitment_negotiation import read_message
from collaboration_dynamic_native import DynamicNative
from collaboration_protocol import new_id,ProtocolError,encode
import test_collaboration_commitment_github as fixture


class AttentionTests(unittest.TestCase):
    setUp=fixture.GitHubNegotiationTests.setUp
    node=fixture.GitHubNegotiationTests.node
    tick=fixture.GitHubNegotiationTests.tick

    def setup_two(self):
        self.one={**self.m,"id":"1"*32,"goal":"Improve parser","paths":["a.py"]}
        self.two={**self.m,"id":"2"*32,"goal":"Improve formatting","paths":["b.py"]}
        for n in (self.a,self.b):
            n.close(self.m["id"],42)
            n.multiple_objectives=True
            n.register(self.one,[1],4,owner=42,generation=self.gen)
            n.register(self.two,[2],4,owner=42,generation=self.gen)

    def offer(self,m,number,performer="silverwolf"):
        def decide(data):
            self.assertEqual(data["manifest"],m)
            self.assertEqual(data["routes"],[number])
            self.assertEqual(set(data["context"]),{str(number)})
            return dict(action="offer",number=number,text="Could you implement this change?",
                offer=dict(performer=performer,mode="development",goal=m["goal"],
                           criteria=["Correct implementation"],paths=m["paths"],dependencies=[],
                           deadline=1900,supersedes=None))
        return decide

    def accept(self,m,number):
        def decide(data):
            self.assertEqual(data["manifest"],m)
            self.assertEqual(data["routes"],[number])
            a=data["actions"][0]
            return dict(action="accept",number=number,text="I can take this task.",
                        commitment_id=a["commitment_id"],payload={})
        return decide

    def visits(self,n):
        with closing(n.store.connect()) as db:
            return dict(db.execute("SELECT objective_id,visits FROM dynamic_attention"))

    def view(self,n,m):
        return n.neg.ledger.view(m["id"],owner=42,generation=self.gen)

    def test_a01_explicit_opt_in_and_atomic_overlap_denial(self):
        with self.assertRaisesRegex(ProtocolError,"dynamic_pilot_busy"):
            self.a.register({**self.m,"id":new_id(),"paths":["b.py"]},[2],4,owner=42,generation=self.gen)
        self.setup_two()
        denied={**self.m,"id":new_id(),"paths":["A.py"]}
        with self.assertRaisesRegex(ProtocolError,"attention_path_overlap"):
            self.a.register(denied,[3],4,owner=42,generation=self.gen)
        with self.assertRaisesRegex(ProtocolError,"attention_route_overlap"):
            self.a.register({**denied,"paths":["c.py"]},[2],4,owner=42,generation=self.gen)
        self.assertIsNone(self.view(self.a,denied))
        # Invalid local owner rolls back both registration records.
        with self.assertRaises(ProtocolError):
            self.a.register({**denied,"paths":["c.py"]},[3],4,owner=0,generation=self.gen)
        self.assertIsNone(self.view(self.a,denied))
        self.assertEqual(len(self.a.scopes(self.gen,self.owners)),2)

    def test_a02_round_robin_actual_negotiations_and_context_isolation(self):
        self.setup_two()
        self.assertTrue(self.tick(self.a,self.offer(self.one,1)))
        self.assertTrue(self.tick(self.a,self.offer(self.two,2)))
        self.assertEqual(self.remote.posts,[])
        self.assertTrue(self.tick(self.a))
        self.assertTrue(self.tick(self.a))
        self.assertEqual([read_message(x["body"])["objective_id"] for x in self.remote.posts],
                         [self.one["id"],self.two["id"]])
        self.assertTrue(self.tick(self.b,self.accept(self.one,1)))
        self.assertTrue(self.tick(self.b,self.accept(self.two,2)))
        self.assertTrue(self.tick(self.b))
        self.assertTrue(self.tick(self.b))
        self.assertTrue(self.tick(self.a,{"action":"wait"}))
        self.assertTrue(self.tick(self.a,{"action":"wait"}))
        for m in (self.one,self.two):
            self.assertEqual(self.view(self.a,m),self.view(self.b,m))
            self.assertEqual(self.view(self.a,m)["commitments"][0]["state"],"accepted")
        self.assertEqual(self.visits(self.a),{self.one["id"]:3,self.two["id"]:3})
        self.assertEqual(len(self.remote.posts),4)

    def test_a03_restart_retains_attention_order_and_lost_post_isolated(self):
        self.setup_two()
        self.assertTrue(self.tick(self.a,self.offer(self.one,1)))
        self.a=self.node("ragna")  # persisted contexts survive opt-in default
        self.assertTrue(self.tick(self.a,self.offer(self.two,2)))
        self.remote.lose=True
        with self.assertRaises(OSError):
            self.tick(self.a)
        self.assertTrue(self.tick(self.a))  # other objective publishes
        self.assertEqual(len(self.remote.posts),2)
        self.a=self.node("ragna")
        self.assertFalse(self.tick(self.a))  # exact receipt reconciliation
        self.assertEqual(len(self.remote.posts),2)
        self.assertEqual(self.view(self.a,self.one)["commitments"][0]["state"],"offered")
        self.assertEqual(self.view(self.a,self.two)["commitments"][0]["state"],"offered")
        self.assertEqual(self.visits(self.a),{self.one["id"]:3,self.two["id"]:2})

    def test_a04_frozen_completion_does_not_freeze_other_context(self):
        self.setup_two()
        # Controlled persisted intent fixture, not a valid completion vote.
        with closing(self.a.store.connect()) as db,db:
            db.execute("INSERT INTO dynamic_completion_intents VALUES (?,?,?)",
                       (self.one["id"],new_id(),encode({"fixture":True})))
        self.assertFalse(self.tick(self.a))
        self.assertTrue(self.tick(self.a,self.offer(self.two,2)))
        self.assertFalse(self.tick(self.a))
        self.assertTrue(self.tick(self.a))
        self.assertEqual(len(self.remote.posts),1)
        self.assertEqual(read_message(self.remote.posts[0]["body"])["objective_id"],self.two["id"])

    def test_a05_unreachable_route_and_expiry_do_not_starve_other_context(self):
        self.setup_two()
        original=self.a.request
        def request(path,body=None):
            if "/issues/1" in path:
                raise OSError("unreachable issue")
            return original(path,body)
        self.a.request=request
        self.assertFalse(self.tick(self.a))
        self.assertTrue(self.tick(self.a,self.offer(self.two,2)))
        self.assertFalse(self.tick(self.a))
        self.assertTrue(self.tick(self.a))
        self.assertEqual(len(self.remote.posts),1)
        self.a.close(self.one["id"],42)
        self.assertEqual(select(self.a,self.gen,self.owners),self.two["id"])
        self.now=2000
        self.assertIsNone(select(self.a,self.gen,self.owners))

    def test_a06_native_lane_remains_single_with_multiple_contexts(self):
        self.setup_two()
        self.tick(self.b,self.offer(self.one,1,"ragna"))
        self.tick(self.b,self.offer(self.two,2,"ragna"))
        self.tick(self.b)
        self.tick(self.b)
        self.tick(self.a,self.accept(self.one,1))
        self.tick(self.a,self.accept(self.two,2))
        self.tick(self.a)
        bridge=DynamicNative(self.a)
        for m in (self.one,self.two):
            bridge.enable(m["id"],1,owner=42,generation=self.gen)
        first=bridge.claim(self.gen,self.owners)
        self.assertIsNotNone(first)
        self.assertEqual(first["objective_id"],self.one["id"])
        self.tick(self.a)
        self.assertEqual(self.view(self.a,self.two)["commitments"][0]["state"],"accepted")
        self.assertIsNone(bridge.claim(self.gen,self.owners))
        # An uncertain first reservation remains a barrier after restart.
        self.a=self.node("ragna")
        self.assertIsNone(DynamicNative(self.a).claim(self.gen,self.owners))

    def test_a07_bounded_registration_and_stop(self):
        self.setup_two()
        for i in (3,4):
            self.a.register({**self.m,"id":str(i)*32,"paths":[f"{i}.py"]},[i],4,
                            owner=42,generation=self.gen)
        with self.assertRaisesRegex(ProtocolError,"attention_objective_limit"):
            self.a.register({**self.m,"id":"5"*32,"paths":["5.py"]},[5],4,
                            owner=42,generation=self.gen)
        self.control.stop()
        self.assertFalse(self.tick(self.a))
        self.assertEqual(self.visits(self.a),{})
        self.assertEqual(self.remote.posts,[])

    def test_a08_host_recovery_unblocks_independent_objective_without_replay(self):
        from test_collaboration_dynamic_native import Host
        from collaboration_dynamic_native import tick
        self.setup_two()
        self.tick(self.b,self.offer(self.one,1,"ragna"))
        self.tick(self.b,self.offer(self.two,2,"ragna"))
        self.tick(self.b)
        self.tick(self.b)
        self.tick(self.a,self.accept(self.one,1))
        self.tick(self.a,self.accept(self.two,2))
        self.tick(self.a)
        bridge=DynamicNative(self.a)
        for m in (self.one,self.two):
            bridge.enable(m["id"],1,owner=42,generation=self.gen)
        first=bridge.claim(self.gen,self.owners)
        self.assertEqual(first["objective_id"],self.one["id"])
        self.tick(self.a)
        self.assertIsNone(bridge.claim(self.gen,self.owners))
        host=Host(self,bridge)
        tick(host,bridge,self.gen)
        mission=host.missions.latest(host._mission_policy(self.gen))
        self.assertEqual(mission["shared_origin"]["shared_id"],self.two["id"])
        self.assertIsNone(host.missions.by_shared_origin(first["origin"]))
        with closing(self.a.store.connect()) as db:
            self.assertEqual(db.execute("SELECT objective_id,state FROM dynamic_launches ORDER BY objective_id").fetchall(),
                [(self.one["id"],"observed"),(self.two["id"],"launched")])
        tick(host,bridge,self.gen)
        self.assertEqual(host.missions.latest(host._mission_policy(self.gen))["mission_id"],mission["mission_id"])
