"""Advanced mission receipts: real Host claims and synthetic CWA transport."""
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from agent_control import ControlState
from github_work import ChatRegistry
from mission_cognition import MissionCognition, CognitionFailure
from mission_extended_cognition import claim_or_pending, turn, _select
from mission_goal_cognitive_runtime import transaction
from project_cognitive_runtime import install
import test_mission_cognitive_runtime as transport_fixture
import test_mission_recovery as recovery_fixture
import test_mission_continuation as continuation_fixture
import test_mission_accumulated as accumulated_fixture
import test_mission_review_recovery as retry_fixture
import test_mission_autonomous_loop as native_fixture


class ExtendedMissionCognitionTests(TestCase):
    transport = transport_fixture.MissionCognitiveRuntimeTests.transport

    def fixture(self, kind, retry=False, review=False):
        cls = {"recovery":recovery_fixture.RecoveryTests,
               "continuation":continuation_fixture.ContinuationTests,
               "accumulated":accumulated_fixture.AccumulatedTests,
               "native_review":retry_fixture.AccumulatedRecoveryTests if retry else native_fixture.AutonomousLoopTests}[kind]
        f=cls()
        self.addCleanup(f.doCleanups)
        f.setUp()
        if kind=="recovery":
            if review:
                f.review()
            else:
                f.create()
                f.store.finish_cognition(f.mid,f.policy,reason="format_json")
            m=f.store.claim_recovery(f.policy)
            decision=f.last if review else f.first
            root=f.root
        elif kind=="continuation":
            f.prepare(decision=continuation_fixture.ESCALATE)
            self.assertTrue(f.arm())
            m=f.store.claim_continuation_preview(f.policy)
            decision=continuation_fixture.NEXT
            root=f.root
        elif kind=="accumulated":
            f.complete()
            m=f.claim()
            decision=accumulated_fixture.FINISH
            root=f.f.root
        else:
            if retry:
                prior=f.fail_native()
                self.assertTrue(f.arm(prior))
                root=f.f.root
            else:
                f.second_reviewed()
                f.complete_native("1"*40,"2"*40)
                root=f.root
            m=f.store.claim_native_review(f.policy)
            decision=native_fixture.FOURTH
        self.assertIsNotNone(m)
        registry=ChatRegistry(str(root/"durable-extended-chats.json"),main_id="main")
        registry.remember("mission","mission-chat")
        host=SimpleNamespace(config=SimpleNamespace(cwa_mission_cognition_mode="durable-high"),
            control=ControlState(str(root/"extended-control.json")),missions=f.store,
            mission_cognition=MissionCognition(Mock(),registry,Mock(),agent_name="Fixture"),_shutdown=Event())
        host._mission_policy=lambda generation:replace(f.policy,generation=generation)
        with transaction(f.store,write=True) as db:
            install(db)
        return f,host,m,decision

    def recover(self,f,kind):
        if kind=="recovery":
            f.store.recover_recovery(enabled=True,durable=True)
        elif kind=="continuation":
            f.store.recover_continuation_previews(enabled=True,durable=True)
        elif kind=="accumulated":
            f.store.recover_accumulated_reviews(enabled=True,durable=True)
        else:
            f.store.recover_native_tasks(durable=True,enabled=True)

    def finish(self,f,m,kind,decision):
        if kind=="recovery":
            a=m["recovery_attempt"]
            return f.store.finish_recovery(m["mission_id"],a["phase"],a["event_id"],f.policy,decision=decision)
        if kind=="continuation":
            return f.finish(decision=decision)
        if kind=="accumulated":
            return f.finish(m,decision=decision)
        a=m["task_ledger"][-1]
        return f.store.finish_native_review(m["mission_id"],a["task_no"],a["event_id"],f.policy,
            decision=decision,retry_id=(a["review"].get("recovery") or {}).get("retry_id"))

    def test_all_advanced_attempts_recover_with_original_debit(self):
        for kind,retry,review in (
            ("recovery",False,False),("recovery",False,True),("continuation",False,False),
            ("accumulated",False,False),("native_review",False,False),("native_review",True,False)):
            with self.subTest(kind=kind,retry=retry,review=review):
                f,host,m,d=self.fixture(kind,retry,review)
                calls=self.transport(f,host,d,bound="mission-chat",parent="previous")
                self.assertEqual(turn(host,m,0,kind),d)
                with transaction(f.store) as db:
                    rows=db.execute("SELECT purpose,attempt_id,receipt FROM project_cognitive_responses").fetchall()
                    self.assertEqual(len(rows),1)
                    self.assertEqual(rows[0][:2],_select(m,kind)[1:3])
                    self.assertIsInstance(rows[0][2],bytes)
                self.recover(f,kind)
                p=claim_or_pending(host,f.policy,kind)
                self.assertIsNotNone(p)
                self.assertEqual(p["used_decisions"],m["used_decisions"])
                self.assertEqual(turn(host,p,0,kind),d)
                self.assertEqual(len(calls),1)
                self.assertTrue(self.finish(f,p,kind,d))
                after=f.store.latest(f.policy)
                self.assertEqual(after["used_decisions"],m["used_decisions"])
                self.assertEqual(after["used_tasks"],m["used_tasks"])
                self.assertEqual(after["used_worker_turns"],m["used_worker_turns"])
                self.assertEqual(after["status"],"active")
                self.assertIsNone(claim_or_pending(host,f.policy,kind))

    def test_ack_only_is_interrupted_and_not_replayed(self):
        f,host,m,d=self.fixture("recovery")
        calls=self.transport(f,host,d,bound="mission-chat",parent="previous",fail=True)
        for _ in range(2):
            with self.assertRaises(CognitionFailure):
                turn(host,m,0,"recovery")
        self.recover(f,"recovery")
        self.assertEqual(f.store.latest(f.policy)["recoveries"][0]["state"],"interrupted")
        self.assertIsNone(claim_or_pending(host,f.policy,"recovery"))
        self.assertEqual(len(calls),1)

    def test_retry_does_not_reuse_base_attempt_receipt(self):
        f,host,m,d=self.fixture("native_review",retry=True)
        purpose,aid=_select(m,"native_review")[1:3]
        mid=m["mission_id"]
        self.assertTrue(aid.startswith(mid+":3:"))
        self.assertNotEqual(aid,mid+":3:base")
        self.assertEqual(purpose,"mission.review.accumulated.recovery")
        # A base receipt must not preserve a newly claimed retry.
        with transaction(f.store,write=True) as db:
            db.execute("INSERT INTO project_cognitive_responses VALUES (?,?,?,?,?)",
                ("mission.review.accumulated",mid+":3:base",b"old",b"old",b"old"))
        self.recover(f,"native_review")
        self.assertEqual(f.store.latest(f.policy)["task_ledger"][-1]["review"]["state"],"interrupted")
        self.assertIsNone(claim_or_pending(host,f.policy,"native_review"))

    def test_stop_before_ack_denies_advanced_generation(self):
        f,host,m,d=self.fixture("accumulated")
        calls=self.transport(f,host,d,bound="mission-chat",parent="previous",before=host.control.stop)
        with self.assertRaises(CognitionFailure):
            turn(host,m,0,"accumulated")
        self.assertEqual(calls,[])

    def test_reuse_preview_never_becomes_model_attempt(self):
        f=continuation_fixture.ContinuationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.prepare()
        self.assertTrue(f.arm())
        m=f.store.claim_continuation_preview(f.policy)
        self.assertEqual(m["continuation_preview"]["mode"],"reuse")
        self.assertIsNone(_select(m,"continuation"))
        f.store.recover_continuation_previews(enabled=True,durable=True)
        self.assertEqual(f.store.latest(f.policy)["continuation_preview"]["state"],"interrupted")
