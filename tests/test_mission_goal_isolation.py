"""Goal assessment isolation, safe diagnostics and unchanged admission semantics."""
import copy
import json
import hashlib
import unittest
from unittest.mock import Mock

from github_work import ChatRegistry
from mission_cognition import MissionCognition,CognitionFailure
from mission_goal_evaluation import build_contract,goal_prompt,goal_prompt_metrics,goal_diagnostics_status
import test_mission_goal_state as fixture


class GoalIsolationTests(unittest.TestCase):
    setUp=fixture.GoalStateTests.setUp
    response=fixture.GoalStateTests.response

    def evaluator(self):
        self.registry=ChatRegistry(str(self.f.root/"isolated-goal-chats.json"),main_id="main")
        self.registry.remember("mission","controller")
        self.registry.remember("coordinator","coordinator")
        self.registry.remember("developer","developer")
        self.send=Mock()
        self.client=Mock()
        return MissionCognition(self.client,self.registry,self.send,agent_name="Ragna")

    def result(self,cid):
        return Mock(text=self.response(self.m),conversation=Mock(conversation_id=cid))

    def test_fresh_context_for_every_admitted_attempt(self):
        ev=self.evaluator()
        self.send.side_effect=[self.result("fresh-one"),self.result("fresh-two")]
        before=self.registry.path.read_bytes()
        self.assertEqual(ev.goal_turn(self.m),self.response(self.m))
        self.assertEqual(ev.goal_turn(self.m),self.response(self.m))
        self.assertEqual(self.send.call_count,2)
        for call in self.send.call_args_list:
            self.assertIsNone(call.kwargs["conversation"])
            self.assertFalse(call.kwargs["temporary"])
            self.assertTrue(call.kwargs["verify_final_text"])
            self.assertIs(call.kwargs["client"],self.client)
            self.assertEqual(call.args[0],goal_prompt(self.m))
        self.assertEqual(self.registry.path.read_bytes(),before)
        self.assertEqual(self.registry.get("mission"),"controller")

    def test_existing_lane_identity_denied(self):
        ev=self.evaluator()
        for cid in ("main","controller","coordinator","developer",None):
            self.send.return_value=self.result(cid)
            with self.assertRaisesRegex(CognitionFailure,"identity_failed"):
                ev.goal_turn(self.m)
        self.assertEqual(self.send.call_count,5)

    def test_reused_evaluation_identity_denied(self):
        ev=self.evaluator()
        self.send.return_value=self.result("fresh-one")
        ev.goal_turn(self.m)
        with self.assertRaisesRegex(CognitionFailure,"identity_failed"):
            ev.goal_turn(self.m)
        self.assertEqual(self.send.call_count,2)

    def test_transport_error_not_replayed(self):
        ev=self.evaluator()
        error=RuntimeError("PRIVATE RESPONSE")
        error.request_stage="conversation_stream"
        error.status_code=200
        self.send.side_effect=error
        with self.assertLogs("agentrelay",level="DEBUG") as log:
            with self.assertRaisesRegex(CognitionFailure,"transport_failed"):
                ev.goal_turn(self.m)
        self.assertEqual(self.send.call_count,1)
        self.assertNotIn("PRIVATE RESPONSE","\n".join(log.output))
        self.assertNotIn(self.m["goal"],"\n".join(log.output))
        self.assertIn("fresh_context","\n".join(log.output))

    def test_metrics_are_exact_and_read_only(self):
        before=copy.deepcopy(self.m)
        c=build_contract(self.m)
        p=goal_prompt(self.m,contract=c)
        metrics=goal_prompt_metrics(self.m,contract=c,prompt=p)
        self.assertEqual(metrics["prompt_bytes"],len(p.encode("utf-8")))
        self.assertEqual(metrics["prompt_chars"],len(p))
        self.assertEqual(metrics["prompt_sha256"],hashlib.sha256(p.encode("utf-8")).hexdigest())
        self.assertEqual(json.loads(p.split("Contract JSON:\n",1)[1]),c)
        self.assertEqual(metrics["contract_sha256"],c["contract_sha256"])
        report=goal_diagnostics_status(self.m)
        self.assertIn("Reconstructed current prompt",report)
        self.assertIn(c["contract_sha256"],report)
        self.assertNotIn(self.m["goal"],report)
        self.assertEqual(self.m,before)
        self.assertEqual(build_contract(self.m),c)
