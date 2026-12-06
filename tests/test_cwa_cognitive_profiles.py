"""CR-04 native cognitive routing and stream-only decision admission."""
import json
import os
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from agent_relay import AgentRelay, Config
from collaboration_commitment_negotiation import run_turn
from cwa_cognitive_profiles import (DECISION_MODEL, DECISION_PURPOSE, temporary_decision,
                                    resolve_env_profile)
from github_work import BackgroundDeveloper, ChatRegistry
import test_collaboration_commitment_negotiation as negotiation


PARAMS = dict(conversation=None, temporary=False, verify_final_text=True,
              on_dispatch_identity=lambda identity: None)


def config(**kw):
    return replace(Config("s", -123, "main", "auth.json", frozenset()), **kw)


def response(text, cid="temporary-1", **overrides):
    request = dict(requested_model=DECISION_MODEL, sent_model=DECISION_MODEL,
                   observed_model=DECISION_MODEL, sent_reasoning_effort=None,
                   observed_reasoning_effort=None, temporary=True,
                   is_continuation=False, conversation_id=cid,
                   handoff_recovery_mode=None)
    request.update(overrides)
    return SimpleNamespace(text=text, submitted_user_message_id="user-message", request=SimpleNamespace(**request),
        conversation=SimpleNamespace(conversation_id=cid, message_id="message",
                                     finish_reason="stop"))


def fake_client(result, *, done=True, text=None, extra_event=None):
    client = Mock()

    def send(prompt, **kwargs):
        kwargs["on_dispatch_identity"]({"conversation_id":None,"parent_message_id":"root",
            "user_message_id":result.submitted_user_message_id,"temporary":True})
        kwargs["on_token"](result.text if text is None else text)
        if extra_event:
            kwargs["on_event"]({"type": extra_event})
        if done:
            kwargs["on_event"]({"type": "raw_sse_done"})
        return result

    client.send.side_effect = send
    return client


def host(client, **kw):
    return SimpleNamespace(config=config(model="gpt-6-2-thinking",
                          cwa_decision_mode="temporary-instant", **kw),
        _gateway_cwa_blocked=False, client=Mock(),
        _collaboration_cwa_client=client, native_artifacts=None,
        _cwa_request_lock=threading.Lock(), _cwa_request_counter=0)


class CognitiveProfileTests(unittest.TestCase):
    def test_unified_profile_defaults_and_explicit_legacy_are_identical(self):
        self.assertEqual(resolve_env_profile({}), resolve_env_profile({
            "CWA_COGNITION_PROFILE": "custom",
            "CWA_MODEL": "gpt-6", "CWA_REASONING_EFFORT": "high",
            "CWA_DECISION_MODE": "legacy", "CWA_PROJECT_COGNITION_MODE": "legacy",
            "CWA_GOAL_COGNITION_MODE": "legacy", "CWA_MISSION_COGNITION_MODE": "legacy",
            "CWA_COLLABORATION_COGNITION_MODE": "legacy",
        }))
        self.assertEqual(resolve_env_profile({})["model"], "gpt-6")

    def test_unified_native_profile_expands_all_lanes_without_grants(self):
        env = dict(TELEGRAM_BOT_TOKEN="x", TELEGRAM_CHAT_ID="-123",
                   ALLOWED_USER_IDS="10", CWA_CONVERSATION_ID="main",
                   CWA_COGNITION_PROFILE="durable-native")
        with patch("agent_relay.load_dotenv"), patch.dict(os.environ, env, clear=True):
            cfg = Config.from_env()
        self.assertEqual((cfg.model, cfg.effort, cfg.cwa_decision_mode),
                         ("gpt-6-2-thinking", "high", "temporary-instant"))
        for field in ("cwa_project_cognition_mode", "cwa_goal_cognition_mode",
                      "cwa_mission_cognition_mode", "cwa_collaboration_cognition_mode"):
            self.assertEqual(getattr(cfg, field), "durable-high")
        self.assertFalse(cfg.mission_execution_enabled)
        self.assertFalse(cfg.project_intent_cognition)
        self.assertFalse(cfg.collaboration_cognition_enabled)
        self.assertEqual(cfg.conversation_id, "main")

    def test_unified_profile_conflicting_values_and_gateway_rejected(self):
        base = {"CWA_COGNITION_PROFILE": "durable-native"}
        for name, value in (
            ("CWA_MODEL", "gpt-6"), ("CWA_REASONING_EFFORT", "medium"),
            ("CWA_DECISION_MODE", "legacy"), ("CWA_PROJECT_COGNITION_MODE", "legacy"),
            ("CWA_GOAL_COGNITION_MODE", "legacy"), ("CWA_MISSION_COGNITION_MODE", "legacy"),
            ("CWA_COLLABORATION_COGNITION_MODE", "legacy"), ("GATEWAY_MODE", "experimental"),
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                resolve_env_profile({**base, name: value})
        self.assertEqual(resolve_env_profile({**base, "CWA_MODEL": "gpt-6-2-thinking",
                                             "GATEWAY_MODE": "off"}),
                         resolve_env_profile(base))
        with self.assertRaisesRegex(ValueError, "CWA_COGNITION_PROFILE"):
            resolve_env_profile({"CWA_COGNITION_PROFILE": "unknown"})

    def test_explicit_high_env_keeps_legacy_default_and_rejects_medium(self):
        env = dict(TELEGRAM_BOT_TOKEN="x", TELEGRAM_CHAT_ID="-123",
                   ALLOWED_USER_IDS="10", CWA_CONVERSATION_ID="main",
                   CWA_MODEL="gpt-6-2-thinking", CWA_REASONING_EFFORT="high",
                   CWA_DECISION_MODE="temporary-instant")
        with patch("agent_relay.load_dotenv"), patch.dict(os.environ, env, clear=True):
            cfg = Config.from_env()
            self.assertEqual((cfg.model, cfg.effort, cfg.cwa_decision_mode),
                             ("gpt-6-2-thinking", "high", "temporary-instant"))
            os.environ["CWA_REASONING_EFFORT"] = "medium"
            with self.assertRaisesRegex(ValueError, "pinned"):
                Config.from_env()

    def test_existing_chat_and_worker_keep_high_and_identity(self):
        h = host(Mock())
        AgentRelay._cwa_send(h, "chat", purpose="chat", conversation="main",
                             model="gpt-6-2", reasoning_effort=None)
        self.assertEqual(h.client.send.call_args.kwargs["conversation"], "main")
        self.assertEqual(h.client.send.call_args.kwargs["model"], "gpt-6-2-thinking")
        self.assertEqual(h.client.send.call_args.kwargs["reasoning_effort"], "high")
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "chats.json")
            r = ChatRegistry(path, main_id="main")
            r.remember("coordinator", "old-coordinator")
            r.remember("developer", "old-developer")
            c, d = Mock(), Mock()
            for client, cid in ((c, "old-coordinator"), (d, "old-developer")):
                client.send.return_value = response("ok", cid)
            w = BackgroundDeveloper(c, d, ChatRegistry(path, main_id="main"),
                lambda prompt, *, purpose, client, **params:
                    AgentRelay._cwa_send(h, prompt, purpose=purpose, client=client, **params),
                model="gpt-6-2-thinking")
            for lane, client in (("coordinator", c), ("developer", d)):
                w._turn(lane, client, "test", work_id=1)
                params = client.send.call_args.kwargs
                self.assertEqual(params["conversation"], "old-" + lane)
                self.assertEqual(params["model"], "gpt-6-2-thinking")
                self.assertEqual(params["reasoning_effort"], "high")
                self.assertFalse(params.get("temporary", False))

    def test_fresh_decision_routing_exact_client_and_no_fallback(self):
        client = fake_client(response('{"action":"wait"}'))
        h = host(client)
        result = AgentRelay._cwa_send(h, "snapshot", purpose=DECISION_PURPOSE,
                                      client=client, **PARAMS)
        self.assertEqual(result.text, '{"action":"wait"}')
        args = client.send.call_args.kwargs
        self.assertIs(args["temporary"], True)
        self.assertIsNone(args["conversation"])
        self.assertEqual(args["model"], DECISION_MODEL)
        self.assertIsNone(args["reasoning_effort"])
        self.assertNotIn("verify_final_text", args)
        self.assertIs(args["on_dispatch_identity"], PARAMS["on_dispatch_identity"])
        for other in (None, h.client, Mock()):
            with self.assertRaisesRegex(ValueError, "client_denied"):
                AgentRelay._cwa_send(h, "snapshot", purpose=DECISION_PURPOSE,
                                     client=other, **PARAMS)
        client.send.assert_called_once()
        h.client.send.assert_not_called()
        client.send.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            AgentRelay._cwa_send(h, "snapshot", purpose=DECISION_PURPOSE,
                                 client=client, **PARAMS)
        self.assertEqual(client.send.call_count, 2)
        h.client.send.assert_not_called()

    def test_stream_fail_closed(self):
        for client in (
            fake_client(response("{}"), done=False),
            fake_client(response("{}"), text="{"),
            fake_client(response("{}"), extra_event="stream_handoff"),
            fake_client(response("{}", observed_model="gpt-6")),
            fake_client(response("{}", observed_reasoning_effort="extended")),
            fake_client(response("{}", temporary=False)),
            fake_client(response("{}", is_continuation=True)),
            fake_client(response("{}", conversation_id="other")),
        ):
            with self.assertRaisesRegex(ValueError, "stream_unverified"):
                temporary_decision(client, "snapshot", PARAMS)
            client.send.assert_called_once()

    def test_decision_context_refuses_continuation_or_media(self):
        client = Mock()
        for params in ({**PARAMS, "conversation": "existing"},
                       {**PARAMS, "media": ["x"]},
                       {**PARAMS, "verify_final_text": False}):
            with self.assertRaisesRegex(ValueError, "context_denied"):
                temporary_decision(client, "snapshot", params)
        client.send.assert_not_called()

    def test_missing_ack_callback_and_wrong_route_rejected(self):
        client = Mock()
        params = {k:v for k,v in PARAMS.items() if k != "on_dispatch_identity"}
        with self.assertRaisesRegex(ValueError, "context_denied"):
            temporary_decision(client, "snapshot", params)
        h = host(client)
        with self.assertRaisesRegex(ValueError, "dispatch_route_denied"):
            AgentRelay._cwa_send(h, "snapshot", purpose="chat", **PARAMS)
        h.config = replace(h.config, cwa_decision_mode="legacy")
        with self.assertRaisesRegex(ValueError, "dispatch_route_denied"):
            AgentRelay._cwa_send(h, "snapshot", purpose=DECISION_PURPOSE, client=client, **PARAMS)
        client.send.assert_not_called()
        h.client.send.assert_not_called()

    def test_protected_profile_cannot_enable_native_temporary_adapter(self):
        client = Mock()
        cfg = config(model="gpt-6-2-thinking", cwa_decision_mode="temporary-instant",
                     collaboration_cognition_enabled=True, collaboration_dynamic_negotiation=True)
        factory = Mock()
        with self.assertRaisesRegex(ValueError, "require a native"):
            AgentRelay(cfg, Mock(), client, gateway_factory=factory)
        factory.assert_not_called()
        client.send.assert_not_called()

    def test_real_negotiation_still_requires_ledger_admission(self):
        f = negotiation.NegotiationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        client = fake_client(response(json.dumps(f.offer())))
        h = host(client)

        def send(prompt, **kwargs):
            return AgentRelay._cwa_send(h, prompt, **kwargs)

        self.assertTrue(run_turn(f.a, f.control, client, send, generation=f.gen,
            owners=f.owners, permitted=f.permitted, temporary_decisions=True))
        self.assertEqual(f.view(f.a)["commitments"], [])
        self.assertIsNotNone(f.reserve(f.a))
        client.send.assert_called_once()
        h.client.send.assert_not_called()
