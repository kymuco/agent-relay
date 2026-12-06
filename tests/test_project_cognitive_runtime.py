"""Real lane fixtures and synthetic CWA boundary; no network or auth."""
from dataclasses import replace
from types import SimpleNamespace
from threading import Event
from unittest import TestCase
import json
import sqlite3

from agent_control import ControlState
from cognitive_response_contract import bind_intent, bind_dispatch, Observation, capture_receipt, encode_receipt, restore_receipt
from project_cognitive_runtime import turn, recover_lane, claim_or_pending, route_allowed
from project_kernel import canonical
from project_planning import prompt as planning_prompt
import test_project_intent_cognition as intent_fixture
import test_project_planning as planning_fixture
import test_project_consolidation as knowledge_fixture
import test_project_direction_cognition as direction_fixture


class ProjectCognitiveRuntimeTests(TestCase):
    def fixture(self, kind):
        cls = {"intent": intent_fixture.IntentCognitionTests,
               "planning": planning_fixture.PlanningTests,
               "knowledge": knowledge_fixture.ConsolidationTests,
               "direction": direction_fixture.NegotiationCognitionTests}[kind]
        f = cls()
        self.addCleanup(f.doCleanups)
        f.setUp()
        if kind == "intent":
            f.receive()
            lane, policy = f.c, f.policy
        elif kind == "planning":
            f.request()
            lane, policy = f.l, f.p
        elif kind == "knowledge":
            f.result()
            f.grant()
            lane, policy = f.c, f.p
        else:
            f.grant()
            lane, policy = f.l, f.p
        host = SimpleNamespace(config=SimpleNamespace(cwa_project_cognition_mode="durable-high"),
                               _shutdown=Event(), control=ControlState(str(lane.kernel.journal.path)+".control"))
        host._mission_policy = lambda generation: replace(policy, generation=generation)
        purpose = "project." + kind
        recover_lane(host, lane, purpose)
        claim = lane.claim(policy)
        self.assertIsNotNone(claim)
        return f, host, lane, policy, purpose, claim

    def answer(self, f, kind, claim):
        if kind == "planning":
            return f.decision(claim, [planning_fixture.task("a")])
        if kind == "direction":
            return dict(request_sha256=claim["request_sha256"], action="defer", reason="Fixture")
        return f.decision(claim)

    def transport(self, host, lane, raw, *, override=None, before=None, after=None, uid="u", cid="chat"):
        calls = []
        def send(prompt, **params):
            if before:
                before()
            params["on_dispatch_identity"](dict(conversation_id=None, parent_message_id="root",
                                                user_message_id=uid, temporary=False))
            with lane.kernel.transaction() as db:
                row = db.execute("SELECT ack,receipt FROM project_cognitive_responses").fetchone()
                self.assertIsInstance(row[0], bytes)
                self.assertIsNone(row[1])
            calls.append(prompt)
            if after:
                after()
            request = dict(requested_model="gpt-6-2-thinking", sent_model="gpt-6-2-thinking",
                           observed_model="gpt-6-2-thinking", requested_reasoning_effort="high",
                           sent_reasoning_effort="extended", observed_reasoning_effort="extended",
                           conversation_id=cid, parent_message_id="root", temporary=False,
                           is_continuation=False, has_media=False, handoff_recovery_mode=None)
            request.update(override or {})
            return SimpleNamespace(text=raw, request=SimpleNamespace(**request),
                                   submitted_user_message_id=uid,
                                   conversation=SimpleNamespace(conversation_id=cid, message_id="assistant",
                                                                finish_reason="stop"))
        host._cwa_send = send
        return calls

    def test_four_lanes_share_durable_response_and_local_recovery(self):
        for kind in ("intent", "planning", "knowledge", "direction"):
            with self.subTest(kind=kind):
                f, host, lane, policy, purpose, claim = self.fixture(kind)
                raw = json.dumps(self.answer(f, kind, claim))
                calls = self.transport(host, lane, raw)
                d, cid = turn(host, lane, claim, policy.generation, purpose)
                self.assertEqual(len(calls), 1)
                with lane.kernel.transaction() as db:
                    self.assertIsInstance(db.execute("SELECT receipt FROM project_cognitive_responses").fetchone()[0], bytes)
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM project_cognitive_identities").fetchone()[0], 3)
                # Simulate interruption after receipt, before the ordinary finish.
                recover_lane(host, lane, purpose)
                pending = claim_or_pending(host, lane, purpose, policy)
                self.assertEqual(pending, claim)
                self.assertEqual(turn(host, lane, pending, policy.generation, purpose), (d,cid))
                self.assertEqual(len(calls), 1)
                self.assertTrue(lane.finish(claim, policy, decision=d, cid=cid))
                self.assertFalse(lane.finish(claim, policy, decision=d, cid=cid))

    def test_planning_prompt_roundtrip_preserves_exact_wire_bytes(self):
        f, host, lane, policy, purpose, claim = self.fixture("planning")
        reordered = json.loads(canonical(claim))
        self.assertEqual(reordered, claim)
        self.assertEqual(planning_prompt(reordered), planning_prompt(claim))

    def test_stop_after_ack_fences_settlement_without_second_send(self):
        f, host, lane, policy, purpose, claim = self.fixture("intent")
        calls = self.transport(host, lane, json.dumps(f.decision(claim)), after=host.control.stop)
        d, cid = turn(host, lane, claim, policy.generation, purpose)
        self.assertTrue(host.control.paused)
        self.assertIsNone(host.control.admit(policy.generation,
            lambda: lane.finish(claim, policy, decision=d, cid=cid)))
        self.assertTrue(lane.finish(claim, replace(policy, generation=host.control.generation()),
                                    permitted=False))
        self.assertIsNone(f.view(claim["intent_id"])["model_proposal"])
        self.assertEqual(len(calls), 1)

    def test_second_attempt_cannot_reuse_previous_user_identity(self):
        f, host, lane, policy, purpose, claim = self.fixture("intent")
        calls = self.transport(host, lane, json.dumps(f.decision(claim)))
        d,cid = turn(host,lane,claim,policy.generation,purpose)
        self.assertTrue(lane.finish(claim,policy,decision=d,cid=cid))
        f.receive(msg=3)
        second = lane.claim(policy)
        self.assertIsNotNone(second)
        # Reused ID rejected at the pre-POST callback; no second send.
        # Use a transport that does not assume a single journal row.
        second_calls = []
        def duplicate(prompt, **params):
            params["on_dispatch_identity"](dict(conversation_id=None, parent_message_id="root2",
                                                 user_message_id="u", temporary=False))
            second_calls.append(prompt)
        host._cwa_send = duplicate
        with self.assertRaises((ValueError, sqlite3.IntegrityError)):
            turn(host,lane,second,policy.generation,purpose)
        self.assertEqual(len(calls), 1)
        self.assertEqual(second_calls, [])

    def test_exact_native_callback_route(self):
        from chatgpt_web_adapter import BrowserlessHTTPClient
        from unittest.mock import Mock
        client = object.__new__(BrowserlessHTTPClient)
        host = SimpleNamespace(config=SimpleNamespace(cwa_project_cognition_mode="durable-high",
                   model="gpt-6-2-thinking", effort="high"),
                   client=Mock(), intent_cognition=SimpleNamespace(client=client))
        params = dict(conversation=None, temporary=False, verify_final_text=True,
                      on_dispatch_identity=lambda prepared: None)
        self.assertTrue(route_allowed(host,"project.intent",client,params))
        self.assertFalse(route_allowed(host,"project.planning",client,params))
        self.assertFalse(route_allowed(host,"project.intent",Mock(),params))
        self.assertFalse(route_allowed(host,"project.intent",client,{**params,"temporary":True}))
        self.assertFalse(route_allowed(host,"project.intent",client,{**params,"verify_final_text":False}))
        host._gateway_cwa_blocked=True
        self.assertFalse(route_allowed(host,"project.intent",client,params))

    def test_wrong_model_no_receipt_no_replay(self):
        f, host, lane, policy, purpose, claim = self.fixture("intent")
        calls = self.transport(host, lane, json.dumps(f.decision(claim)),
                               override={"observed_model":"gpt-6-2"})
        with self.assertRaises(ValueError):
            turn(host, lane, claim, policy.generation, purpose)
        with self.assertRaises(ValueError):
            turn(host, lane, claim, policy.generation, purpose)
        self.assertEqual(len(calls), 1)
        recover_lane(host, lane, purpose)
        self.assertIsNone(claim_or_pending(host, lane, purpose, policy))

    def test_invalid_json_preserved_but_never_interpreted(self):
        f, host, lane, policy, purpose, claim = self.fixture("intent")
        calls = self.transport(host, lane, '{"kind":"idea","kind":"requirement"}')
        with self.assertRaises(ValueError):
            turn(host, lane, claim, policy.generation, purpose)
        recover_lane(host, lane, purpose)
        self.assertEqual(claim_or_pending(host, lane, purpose, policy), claim)
        with self.assertRaises(ValueError):
            turn(host, lane, claim, policy.generation, purpose)
        self.assertEqual(len(calls), 1)

    def test_stale_context_before_ack_blocks_generation(self):
        f, host, lane, policy, purpose, claim = self.fixture("intent")
        def stale():
            f.i.classify(claim["intent_id"], "preference", "Optional", raw="classify",
                         owner=10, policy=policy, message_id=3, update_id=103)
        calls = self.transport(host, lane, json.dumps(f.decision(claim)), before=stale)
        with self.assertRaises(ValueError):
            turn(host, lane, claim, policy.generation, purpose)
        self.assertEqual(calls, [])

    def test_receipt_tamper_denied_without_send(self):
        f, host, lane, policy, purpose, claim = self.fixture("intent")
        calls = self.transport(host, lane, json.dumps(f.decision(claim)))
        turn(host, lane, claim, policy.generation, purpose)
        with lane.kernel.transaction(write=True) as db:
            db.execute("UPDATE project_cognitive_responses SET receipt=?", (b'{}',))
        with self.assertRaises(ValueError):
            turn(host, lane, claim, policy.generation, purpose)
        self.assertEqual(len(calls), 1)

    def test_gateway_mode_cannot_enter_native_runtime(self):
        f, host, lane, policy, purpose, claim = self.fixture("intent")
        host._gateway_cwa_blocked = True
        calls = self.transport(host, lane, json.dumps(f.decision(claim)))
        with self.assertRaises(ValueError):
            turn(host, lane, claim, policy.generation, purpose)
        self.assertEqual(calls, [])

    def test_pure_temporary_and_persistent_evidence_are_distinct(self):
        for mode, model, effort, evidence in (
            ("temporary-instant", "gpt-6-2", None, "stream-only"),
            ("fresh-persistent-high", "gpt-6-2-thinking", "extended", "canonical-final"),
        ):
            i = bind_intent(attempt_id="one", purpose="project.intent", generation=0,
                            snapshot_bytes=b"{}", wire_prompt="prompt", mode=mode, max_chars=10, max_bytes=40)
            a = bind_dispatch(i, dict(conversation_id=None, parent_message_id="root", user_message_id="u",
                                      temporary=mode=="temporary-instant"))
            o = Observation("chat", "u", "assistant", "{}", model, model, model, effort, effort,
                            a.temporary, False, "stop", evidence)
            r = capture_receipt(i,a,o)
            self.assertEqual(restore_receipt(i,a,encode_receipt(i,a,r)),r)
            with self.assertRaises(ValueError):
                capture_receipt(i,a,replace(o,evidence="canonical-final" if a.temporary else "stream-only"))
