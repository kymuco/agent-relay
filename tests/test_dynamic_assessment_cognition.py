"""Real dynamic ledgers, controlled transport; no external writes or model calls."""
from contextlib import closing
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import json

from collaboration_dynamic_review import SourceReview
from collaboration_dynamic_objective import ObjectiveAssessment
from collaboration_cognitive_runtime import route_allowed
import test_collaboration_dynamic_review as review_fixture
import test_collaboration_dynamic_objective as goal_fixture


class DynamicAssessmentCognitionTests(TestCase):
    def fixture(self,source):
        f=review_fixture.ReviewTests() if source else goal_fixture.ObjectiveTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        if source:
            f.peer_report()
            f.setup_review()
            lane=SourceReview(f.b,durable=True)
            f.b.source_review=lane
        else:
            f.report()
            lane=ObjectiveAssessment(f.b,durable=True)
            f.b.objective_assessment=lane
        host=SimpleNamespace(config=SimpleNamespace(cwa_collaboration_cognition_mode="durable-high"),
            control=f.control,_shutdown=Event(),_mission_policy=lambda generation:None)
        return f,host,lane

    def transport(self,f,host,source,*,interrupt=False,wrong_model=False,wrapped=False):
        calls=[]
        def send(prompt,**params):
            from cwa_decision_receipts import PROMPT_SUFFIX
            self.assertTrue(prompt.endswith(PROMPT_SUFFIX))
            data=json.loads(prompt.removesuffix(PROMPT_SUFFIX).split("Data JSON:\n",1)[1])
            d=f.assessment(data) if source else f.evaluate(data)
            params["on_dispatch_identity"](dict(conversation_id=None,parent_message_id="root",
                user_message_id="user",temporary=False))
            with closing(f.b.store.connect()) as db:
                ack,receipt=db.execute("SELECT ack,receipt FROM project_cognitive_responses").fetchone()
                self.assertIsInstance(ack,bytes)
                self.assertIsNone(receipt)
            calls.append(prompt)
            if interrupt:
                raise KeyboardInterrupt()
            raw=json.dumps(d)
            if wrapped:
                raw="```json\n"+raw+"\n```"
            return SimpleNamespace(text=raw,submitted_user_message_id="user",
                conversation=SimpleNamespace(conversation_id="fresh-assessment",message_id="assistant",finish_reason="stop"),
                request=SimpleNamespace(requested_model="gpt-6-2-thinking",sent_model="gpt-6-2-thinking",
                    observed_model="gpt-6-2" if wrong_model else "gpt-6-2-thinking",
                    requested_reasoning_effort="high",sent_reasoning_effort="extended",observed_reasoning_effort="extended",
                    conversation_id="fresh-assessment",parent_message_id="root",temporary=False,
                    is_continuation=False,has_media=False,handoff_recovery_mode=None))
        host._cwa_send=send
        return calls

    def run_lane(self,f,host,lane,*,owners=None):
        owners=f.owners if owners is None else owners
        permitted=lambda:f.control.permits(f.gen)
        verified=f.b.scan(f.control,generation=f.gen,owners=f.owners,permitted=permitted)
        self.assertTrue(verified)
        return lane.tick(f.control,object(),host._cwa_send,generation=f.gen,owners=owners,
            permitted=permitted,verified=verified,host=host,selected_objective=f.m["id"])

    def used(self,f,source):
        return f.used_b() if source else f.used()

    def state(self,f,source):
        return f.review_row()[0] if source else f.records()[0][1]

    def test_both_receipts_recover_without_new_generation_or_debit(self):
        for source in (True,False):
            with self.subTest(source=source):
                f,host,lane=self.fixture(source)
                used=self.used(f,source)
                calls=self.transport(f,host,source,wrapped=True)
                with patch.object(lane,"finish",side_effect=KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        self.run_lane(f,host,lane)
                self.assertEqual(self.used(f,source),used+1)
                lane=type(lane)(f.b,durable=True)
                self.assertEqual(self.state(f,source),"source_observed" if source else "claimed")
                self.assertTrue(self.run_lane(f,host,lane))
                self.assertEqual(self.state(f,source),"assessed")
                self.assertFalse(self.run_lane(f,host,lane))
                self.assertEqual(self.used(f,source),used+1)
                self.assertEqual(len(calls),1)
                self.assertEqual(len(f.remote.posts),3)
                self.assertFalse(f.view(f.b)["execution_authorized"])

    def test_ack_without_receipt_is_interrupted_not_resent(self):
        for source in (True,False):
            with self.subTest(source=source):
                f,host,lane=self.fixture(source)
                calls=self.transport(f,host,source,interrupt=True)
                with self.assertRaises(KeyboardInterrupt):
                    self.run_lane(f,host,lane)
                used=self.used(f,source)
                lane=type(lane)(f.b,durable=True)
                self.assertEqual(self.state(f,source),"interrupted")
                self.assertFalse(self.run_lane(f,host,lane))
                self.assertEqual(self.used(f,source),used)
                self.assertEqual(len(calls),1)

    def test_revoked_owner_discards_saved_objective(self):
        f,host,lane=self.fixture(False)
        calls=self.transport(f,host,False)
        with patch.object(lane,"finish",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_lane(f,host,lane)
        lane=ObjectiveAssessment(f.b,durable=True)
        self.assertTrue(self.run_lane(f,host,lane,owners=set()))
        self.assertNotEqual(self.state(f,False),"assessed")
        self.assertEqual(len(calls),1)
        self.assertEqual(len(f.remote.posts),3)

    def test_frozen_objective_rejects_saved_assessment(self):
        f,host,lane=self.fixture(False)
        calls=self.transport(f,host,False)
        with patch.object(lane,"finish",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_lane(f,host,lane)
        with closing(f.b.store.connect()) as db,db:
            db.execute("INSERT INTO dynamic_completion_intents VALUES (?,?,?)",
                       (f.m["id"],"fixture-frozen",b"{}"))
        lane=ObjectiveAssessment(f.b,durable=True)
        self.assertTrue(self.run_lane(f,host,lane))
        self.assertNotEqual(self.state(f,False),"assessed")
        self.assertEqual(len(calls),1)
        self.assertEqual(len(f.remote.posts),3)

    def test_wrong_model_never_establishes_assessment(self):
        f,host,lane=self.fixture(False)
        calls=self.transport(f,host,False,wrong_model=True)
        self.assertTrue(self.run_lane(f,host,lane))
        self.assertEqual(self.state(f,False),"transport_failed")
        with closing(f.b.store.connect()) as db:
            self.assertEqual(db.execute("SELECT receipt FROM project_cognitive_responses").fetchone(),(None,))
        self.assertEqual(len(calls),1)

    def test_exact_native_routes_only(self):
        from chatgpt_web_adapter import BrowserlessHTTPClient
        _,host,_=self.fixture(False)
        client=object.__new__(BrowserlessHTTPClient)
        host._collaboration_cwa_client=client
        host.config.model="gpt-6-2-thinking"
        host.config.effort="high"
        params=dict(conversation=None,temporary=False,verify_final_text=True,on_dispatch_identity=lambda _:None)
        for purpose in ("collaboration.dynamic_source_review","collaboration.dynamic_objective_assessment"):
            self.assertTrue(route_allowed(host,purpose,client,params))
            self.assertFalse(route_allowed(host,purpose,client,{**params,"temporary":True}))
            self.assertFalse(route_allowed(host,purpose,object(),params))
        host._gateway_cwa_blocked=True
        self.assertFalse(route_allowed(host,"collaboration.dynamic_source_review",client,params))
