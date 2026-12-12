"""CR-05: simulated CWA boundary, real durable journal. No live calls."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
import json

from agent_control import ControlState
from agent_events import EventJournal
from gateway_cwa import GatewayCwaTransport, BrowserlessHTTPClient
from gateway_cognition import GatewayCognition
from gateway_bootstrap import factory_from_env
from mission_gateway_loop import proposal


class ProtectedCwaTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.journal = EventJournal(root / "events.sqlite3", "bot-5")
        self.control = ControlState(str(root / "control.json"))
        self.client = object.__new__(BrowserlessHTTPClient)
        self.transport = GatewayCwaTransport(self.client, self.journal, self.control,
                                             forbidden=lambda: {"persistent-main"})
        self.calls = []

    def rows(self):
        with closing(self.journal._connect()) as db:
            return db.execute("SELECT intent,ack,receipt FROM gateway_cwa_turns ORDER BY rowid").fetchall()

    def send(self, text, *, changes=None, done=True, before_ack=None,
             after_ack=None, after_stream=None, identities=None):
        changes = changes or {}
        ids = identities or [uuid4().hex for _ in range(4)]
        parent, user, conversation, assistant = ids

        def fake(client, prompt, **kw):
            self.assertIs(client, self.client)
            self.calls.append(kw)
            self.assertIs(kw["temporary"], True)
            self.assertIsNone(kw["conversation"])
            for denied in ("media", "verify_final_text", "reconcile_stalled_stream", "deep_research"):
                self.assertNotIn(denied, kw)
            self.assertIsNone(self.rows()[-1][1])
            if before_ack:
                before_ack()
            kw["on_dispatch_identity"](dict(conversation_id=None,
                parent_message_id=parent, user_message_id=user, temporary=True))
            self.assertIsNotNone(self.rows()[-1][1])
            self.assertIsNone(self.rows()[-1][2])
            if after_ack:
                after_ack()
            kw["on_token"](text)
            if done:
                kw["on_event"](dict(type="raw_sse_done"))
            if after_stream:
                after_stream()
            model = kw["model"]
            effort = kw["reasoning_effort"]
            wire_effort = "extended" if effort == "high" else None
            diag = dict(requested_model=model, sent_model=model, observed_model=model,
                        requested_reasoning_effort=effort, sent_reasoning_effort=wire_effort,
                        observed_reasoning_effort=wire_effort, conversation_id=conversation,
                        parent_message_id=parent, temporary=True, is_continuation=False,
                        has_media=False, handoff_recovery_mode=None)
            diag.update(changes)
            return SimpleNamespace(text=text, request=SimpleNamespace(**diag),
                submitted_user_message_id=user, conversation=SimpleNamespace(
                    conversation_id=conversation, message_id=assistant, finish_reason="stop"))
        return patch.object(BrowserlessHTTPClient, "send", fake)

    def test_high_developer_wrapper_and_original_stream_receipt(self):
        raw = '\x60\x60\x60json\n{"action":"stop"}\n\x60\x60\x60'
        with self.send(raw):
            result = self.transport("proposal")
        self.assertEqual(proposal(result), {"action":"stop"})
        intent, ack, receipt = self.rows()[0]
        self.assertEqual(json.loads(intent)["mode"], "temporary-high")
        evidence = json.loads(receipt)["observation"]
        self.assertEqual(evidence["raw"], raw)
        self.assertEqual(evidence["evidence"], "stream-only")
        self.assertEqual(self.calls[0]["model"], "gpt-6-2-thinking")
        self.assertEqual(self.calls[0]["reasoning_effort"], "high")

    def test_unbound_negotiation_denied_and_complex_review_high(self):
        c = GatewayCognition(self.transport)
        params = dict(conversation=None, temporary=False, verify_final_text=True)
        with patch.object(BrowserlessHTTPClient, "send") as send:
            with self.assertRaises(ValueError):
                c.collaboration("snapshot", purpose="collaboration.dynamic_negotiation", **params)
            send.assert_not_called()
        with self.send('{"action":"wait"}'):
            result = c.collaboration("snapshot", purpose="collaboration.dynamic_source_review", **params)
        self.assertEqual(json.loads(result.text), {"action":"wait"})
        self.assertEqual(self.calls[-1]["model"], "gpt-6-2-thinking")
        self.assertEqual(len(self.rows()), 1)

    def test_stop_before_ack_and_no_retry_after_ambiguous_send(self):
        with self.send("{}", before_ack=self.control.stop):
            with self.assertRaisesRegex(ValueError, "gateway_model_response_unavailable"):
                self.transport("proposal")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.rows()[0][1:], (None, None))
        self.control.resume()
        def fail():
            raise OSError("private provider error")
        with self.send("{}", after_ack=fail):
            with self.assertRaisesRegex(ValueError, "^gateway_model_response_unavailable$"):
                self.transport("proposal")
        self.assertEqual(len(self.calls), 2)
        self.assertIsNotNone(self.rows()[1][1])
        self.assertIsNone(self.rows()[1][2])
        # Constructor/restart does not automatically replay any reservation.
        with patch.object(BrowserlessHTTPClient, "send") as send:
            GatewayCwaTransport(self.client, self.journal, self.control)
            send.assert_not_called()

    def test_wrong_diagnostics_missing_done_and_persistent_identity_rejected(self):
        for changes, done in (({"observed_model":"gpt-6-2"}, True),
                              ({"temporary":False}, True),
                              ({"is_continuation":True}, True),
                              ({"has_media":True}, True),
                              ({"parent_message_id":"wrong"}, True), ({}, False)):
            with self.subTest(changes=changes, done=done), self.send("{}", changes=changes, done=done):
                with self.assertRaises(ValueError):
                    self.transport("proposal")
                self.assertIsNone(self.rows()[-1][2])
        ids = ["parent", "user", "persistent-main", "assistant"]
        with self.send("{}", identities=ids):
            with self.assertRaises(ValueError):
                self.transport("proposal")
        self.assertIsNone(self.rows()[-1][2])

    def test_duplicate_keys_and_stopped_receipt_never_returned(self):
        with self.send('{"action":"stop","action":"read_file"}'):
            with self.assertRaises(ValueError):
                self.transport("proposal")
        self.assertIsNotNone(self.rows()[-1][2])
        with self.send('{"action":"stop"}', after_stream=self.control.stop):
            with self.assertRaises(ValueError):
                self.transport("proposal")
        self.assertIsNotNone(self.rows()[-1][2])

    def test_planning_decoder_diagnostics_do_not_replay_or_leak(self):
        from project_planning_recovery import Failure
        for raw,code in (('{"x":1,"x":2}',"gateway_response_duplicate_key"),
                         ('private raw prose',"gateway_response_envelope_rejected"),
                         ('{"x":NaN}',"gateway_response_nonfinite")):
            with self.subTest(code=code), self.send(raw):
                with self.assertRaises(Failure) as e:
                    self.transport.turn("plan",purpose="gateway.project_planning")
                self.assertEqual((e.exception.stage,e.exception.code),("transport",code))
                self.assertIsNone(e.exception.cid)
                self.assertNotIn(raw,str(e.exception))
                self.assertIsNotNone(self.rows()[-1][2])
        self.assertEqual(len(self.calls),3)
        self.assertEqual(len(self.rows()),3)

    def test_planning_transport_uncertain_is_not_repairable(self):
        from project_planning_recovery import Failure
        def fail():
            raise OSError("private provider detail")
        with self.send("{}",after_ack=fail):
            with self.assertRaises(Failure) as e:
                self.transport.turn("plan",purpose="gateway.project_planning")
        self.assertEqual(e.exception.code,"gateway_transport_io")
        self.assertIsNone(e.exception.cid)
        self.assertEqual(len(self.calls),1)
        self.assertIsNone(self.rows()[0][2])

    def test_route_denied_before_client_and_bootstrap_no_legacy_key(self):
        c = GatewayCognition(self.transport)
        with patch.object(BrowserlessHTTPClient, "send") as send:
            with self.assertRaises(ValueError):
                c.collaboration("snapshot", purpose="collaboration.dynamic_negotiation",
                    conversation="persistent-main", temporary=False, verify_final_text=True)
            with self.assertRaises(ValueError):
                self.transport.turn("snapshot", purpose="unknown")
            send.assert_not_called()
        cfg = SimpleNamespace(agent_profile="ragna", work_enabled=True,
            work_executor="github", mission_execution_enabled=True,
            mission_cognition_enabled=True, action_mode="execute", work_ci_verify=True,
            action_auto_projects={"demo"}, auth_file="auth.json")
        env = dict(GATEWAY_MODE="experimental", GATEWAY_EXPERIMENTAL_ACK="on",
            GATEWAY_SOURCE_EGRESS_ACK="on", GATEWAY_PROJECTS="demo=55",
            GATEWAY_MODEL_PROVIDER="cwa", GATEWAY_GITHUB_TOKEN_FILE="token")
        self.assertTrue(callable(factory_from_env(env, cfg)))
        for key in ("GATEWAY_MODEL", "GATEWAY_MODEL_KEY_FILE"):
            with self.assertRaises(ValueError):
                factory_from_env({**env, key:"legacy"}, cfg)


    def test_protected_negotiation_recovers_saved_claim_without_second_send(self):
        from agent_relay import AgentRelay
        from collaboration_commitment_negotiation import run_turn
        from gateway_cognition import protected_temporary_decisions
        from gateway_isolation import DisabledCWA
        from gateway_runtime import GatewayRuntime
        import test_collaboration_commitment_negotiation as fixtures

        f = fixtures.NegotiationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        transport = GatewayCwaTransport(self.client, self.journal, f.control)
        gateway = GatewayCognition(transport)
        runtime = object.__new__(GatewayRuntime)
        runtime.propose = transport
        disabled = DisabledCWA()
        h = SimpleNamespace(config=SimpleNamespace(cwa_decision_mode="legacy"),
                            _gateway_cwa_blocked=True, _gateway_cognition=gateway,
                            _gateway_runtime=runtime, _collaboration_cwa_client=disabled)
        raw = "<escape>" + json.dumps(f.offer()) + "</escape>"

        def fake(client, prompt, **kw):
            self.assertIs(client, self.client)
            self.calls.append(kw)
            self.assertEqual(kw["model"], "gpt-6-2")
            self.assertIs(kw["temporary"], True)
            self.assertIsNone(kw["conversation"])
            self.assertIsNone(kw["reasoning_effort"])
            kw["on_dispatch_identity"](dict(conversation_id=None,
                parent_message_id="root", user_message_id="user", temporary=True))
            kw["on_token"](raw)
            kw["on_event"](dict(type="raw_sse_done"))
            return SimpleNamespace(text=raw, submitted_user_message_id="user",
                request=SimpleNamespace(requested_model="gpt-6-2", sent_model="gpt-6-2",
                    observed_model="gpt-6-2", requested_reasoning_effort=None,
                    sent_reasoning_effort=None, observed_reasoning_effort=None,
                    conversation_id="temp", parent_message_id="root", temporary=True,
                    is_continuation=False, has_media=False, handoff_recovery_mode=None),
                conversation=SimpleNamespace(conversation_id="temp",
                    message_id="assistant", finish_reason="stop"))

        def turn(n):
            return run_turn(n, f.control, disabled,
                lambda prompt, **kw: AgentRelay._cwa_send(h, prompt, **kw),
                generation=f.gen, owners=f.owners, permitted=f.permitted,
                temporary_decisions=protected_temporary_decisions(h))

        self.assertTrue(protected_temporary_decisions(h))
        with patch.object(BrowserlessHTTPClient, "send", fake), patch.object(f.a, "finish", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                turn(f.a)
        with closing(f.a.ledger.connect()) as db:
            self.assertEqual(db.execute("SELECT raw FROM dynamic_cwa_responses").fetchone(), (raw.encode(),))
        reopened = f.node("ragna")
        with patch.object(BrowserlessHTTPClient, "send") as send:
            self.assertTrue(turn(reopened))
            send.assert_not_called()
        self.assertEqual(len(self.calls), 1)
        self.assertIsNotNone(f.reserve(reopened))
        self.assertIsNone(f.reserve(reopened))
        self.assertEqual(self.rows(), [])  # exactly one owning receipt journal
