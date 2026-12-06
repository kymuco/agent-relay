"""Shared durable goal assessment using the real mission-store fixture."""
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from dataclasses import replace
import json

from agent_control import ControlState
from mission_cognition import MissionCognition, CognitionFailure
from mission_goal_evaluation import build_contract, contract_bytes
from mission_goal_cognitive_runtime import attempt_id, claim_or_pending, turn, route_allowed, transaction
from project_cognitive_runtime import install
import test_mission_goal_state as fixture
import test_mission_post_goal as post_fixture


class GoalCognitiveRuntimeTests(TestCase):
    def fixture(self, attachment=False, post=False):
        f = post_fixture.PostGoalTests() if post else fixture.GoalStateTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        if post:
            f.prepare()
            m = f.claim()
        else:
            self.assertTrue(f.arm())
            m = f.store.claim_goal_evaluation(f.policy)
        self.assertIsNotNone(m)
        path = Path(f.store.journal.path)
        control = ControlState(str(path) + ".goal-control")
        registry = SimpleNamespace(main_id="main", get=lambda key:key)
        cognition = MissionCognition(Mock(), registry, Mock(), agent_name="Fixture", goal_attachment=attachment)
        host = SimpleNamespace(config=SimpleNamespace(cwa_goal_cognition_mode="durable-high"),
            control=control, missions=f.store, mission_cognition=cognition, _shutdown=Event())
        host._mission_policy = lambda generation: replace(f.policy, generation=generation)
        # Install before dispatch. Already claimed by the real mission store.
        with transaction(f.store,write=True) as db:
            install(db)
        return f, host, m

    def transport(self,f,host,m,*,attachment=False,raw=None,fail=False,before=None):
        calls=[]
        def send(prompt,**params):
            if attachment:
                self.assertEqual(Path(params["media"][0]).read_bytes(),contract_bytes(build_contract(m)))
            else:
                self.assertNotIn("media",params)
            if before:
                before()
            params["on_dispatch_identity"](dict(conversation_id=None,parent_message_id="root",
                                               user_message_id="user",temporary=False))
            with transaction(f.store) as db:
                row=db.execute("SELECT ack,receipt FROM project_cognitive_responses WHERE purpose='mission.goal_evaluation'").fetchone()
                self.assertIsInstance(row[0],bytes)
                self.assertIsNone(row[1])
            calls.append(prompt)
            if fail:
                raise OSError("synthetic lost response")
            return SimpleNamespace(text=f.response(m) if raw is None else raw,
                conversation=SimpleNamespace(conversation_id="fresh-goal",message_id="assistant",finish_reason="stop"),
                submitted_user_message_id="user",request=SimpleNamespace(
                    requested_reasoning_effort="high",conversation_id="fresh-goal",parent_message_id="root",
                    handoff_recovery_mode=None,has_media=attachment,requested_model="gpt-6-2-thinking",
                    sent_model="gpt-6-2-thinking",observed_model="gpt-6-2-thinking",sent_reasoning_effort="extended",
                    observed_reasoning_effort="extended",temporary=False,is_continuation=False))
        host._cwa_send=send
        return calls

    def test_inline_and_attachment_resume_without_second_send_or_debit(self):
        for attachment in (False,True):
            with self.subTest(attachment=attachment):
                f,host,m=self.fixture(attachment)
                calls=self.transport(f,host,m,attachment=attachment)
                text=turn(host,m,f.policy.generation)
                self.assertEqual(json.loads(text),json.loads(f.response(m)))
                self.assertEqual(len(calls),1)
                f.store.recover_goal_evaluation(enabled=True,durable=True)
                pending=claim_or_pending(host,f.policy)
                self.assertEqual(attempt_id(pending),attempt_id(m))
                self.assertEqual(pending["used_decisions"],m["used_decisions"])
                self.assertEqual(turn(host,pending,f.policy.generation),text)
                self.assertEqual(len(calls),1)
                self.assertTrue(f.store.finish_goal_evaluation(m["mission_id"],m["goal_evaluation"]["request"],
                    f.policy,text=text))
                after=f.store.latest(f.policy)
                self.assertEqual(after["goal_evaluation"]["state"],"observed")
                self.assertEqual(after["status"],"active")
                self.assertEqual(after["used_decisions"],m["used_decisions"])
                self.assertEqual(after["task_ledger"],m["task_ledger"])

    def test_ack_without_receipt_interrupted_not_replayed(self):
        f,host,m=self.fixture()
        calls=self.transport(f,host,m,fail=True)
        with self.assertRaises(CognitionFailure):
            turn(host,m,f.policy.generation)
        with self.assertRaises(CognitionFailure):
            turn(host,m,f.policy.generation)
        f.store.recover_goal_evaluation(enabled=True,durable=True)
        self.assertEqual(f.store.latest(f.policy)["goal_evaluation"]["state"],"interrupted")
        self.assertEqual(len(calls),1)
        self.assertIsNone(claim_or_pending(host,f.policy))

    def test_saved_malformed_response_is_not_a_new_send_permit(self):
        f,host,m=self.fixture()
        calls=self.transport(f,host,m,raw='{"x":1,"x":2}')
        for _ in range(2):
            with self.assertRaises(CognitionFailure) as cm:
                turn(host,m,f.policy.generation)
            self.assertEqual(cm.exception.code,"format_json")
        self.assertEqual(len(calls),1)
        f.store.recover_goal_evaluation(enabled=True,durable=True)
        self.assertEqual(attempt_id(claim_or_pending(host,f.policy)),attempt_id(m))

    def test_stop_before_ack_denies_dispatch(self):
        f,host,m=self.fixture()
        calls=self.transport(f,host,m,before=host.control.stop)
        with self.assertRaises(CognitionFailure):
            turn(host,m,f.policy.generation)
        self.assertEqual(calls,[])
        f.store.recover_goal_evaluation(enabled=True,durable=True)
        self.assertEqual(f.store.latest(f.policy)["goal_evaluation"]["state"],"interrupted")

    def test_retry_identity_and_deterministic_contract(self):
        f,host,m=self.fixture()
        later={**m,"goal_evaluation_history":[m["goal_evaluation"]]}
        self.assertNotEqual(attempt_id(m),attempt_id(later))
        c=build_contract(m)
        self.assertEqual(contract_bytes(c),contract_bytes(json.loads(json.dumps(c,sort_keys=True))))

    def test_post_expiry_receipt_recovers_without_reactivation(self):
        f,host,m=self.fixture(post=True)
        calls=self.transport(f,host,m)
        text=turn(host,m,f.policy.generation)
        f.store.recover_goal_evaluation(enabled=True,durable=True)
        pending=claim_or_pending(host,f.policy)
        self.assertEqual(attempt_id(m),attempt_id(pending))
        self.assertEqual(turn(host,pending,f.policy.generation),text)
        self.assertEqual(len(calls),1)
        self.assertTrue(f.store.finish_goal_evaluation(m["mission_id"],m["goal_evaluation"]["request"],
            f.policy,text=text))
        after=f.store.latest(f.policy)
        self.assertEqual(after["status"],"expired")
        self.assertEqual(after["goal_evaluation"]["state"],"observed")
        self.assertEqual(after["used_decisions"],m["used_decisions"])

    def test_protected_route_cannot_enter_native_assessment(self):
        f,host,m=self.fixture()
        host._gateway_cwa_blocked=True
        calls=self.transport(f,host,m)
        with self.assertRaises(ValueError):
            turn(host,m,f.policy.generation)
        self.assertEqual(calls,[])

    def test_exact_native_route(self):
        from chatgpt_web_adapter import BrowserlessHTTPClient
        f,host,m=self.fixture()
        client=object.__new__(BrowserlessHTTPClient)
        host.mission_cognition.client=client
        host.config.model="gpt-6-2-thinking"
        host.config.effort="high"
        host.client=Mock()
        params=dict(conversation=None,temporary=False,verify_final_text=True,
                    on_dispatch_identity=lambda prepared:None)
        self.assertTrue(route_allowed(host,client,params))
        self.assertFalse(route_allowed(host,Mock(),params))
        self.assertFalse(route_allowed(host,client,{**params,"temporary":True}))
        self.assertFalse(route_allowed(host,client,{**params,"media":["file"]}))
        host._gateway_cwa_blocked=True
        self.assertFalse(route_allowed(host,client,params))
