"""Explicit trust boundary for owner-directed persistent chat, simulated CWA."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from agent_relay import AgentRelay
from gateway_personality import TrustedPersonality, BrowserlessHTTPClient
from gateway_cognition import GatewayCognition
from gateway_cwa import GatewayCwaTransport
from gateway_runtime import GatewayRuntime
from gateway_bootstrap import factory_from_env
from chatgpt_web_adapter.exceptions import RequestError
from cwa_cognitive_profiles import resolve_env_profile


class TrustedPersonalityTests(TestCase):
    def setUp(self):
        self.client=object.__new__(BrowserlessHTTPClient)
        self.permitted=Mock(return_value=True)
        self.lane=TrustedPersonality(self.client,conversation_id="main",
            owners=frozenset({10}),chat_id=-123,permitted=self.permitted)
        self.message=dict(chat=dict(id=-123,type="supergroup"),
            **{"from":dict(id=10,is_bot=False)},message_id=5,text="@ragna hello")
        self.calls=[]

    def send(self, *, changes=None, after_ack=None, no_ack=False, text="hello @ragna"):
        def fake(client,prompt,**kw):
            self.calls.append((client,prompt,kw))
            self.assertIs(client,self.client)
            self.assertEqual((kw["model"],kw["reasoning_effort"],kw["conversation"],
                              kw["temporary"],kw["verify_final_text"]),
                             ("gpt-6-2-thinking","high","main",False,True))
            if not no_ack:
                kw["on_dispatch_identity"](dict(conversation_id="main",
                    parent_message_id="parent",user_message_id="user",temporary=False))
            if after_ack:
                after_ack()
            req=dict(conversation_id="main",parent_message_id="parent",
                temporary=False,is_continuation=True,
                requested_model="gpt-6-2-thinking",sent_model="gpt-6-2-thinking",
                observed_model="gpt-6-2-thinking",requested_reasoning_effort="high",
                sent_reasoning_effort="extended",observed_reasoning_effort="extended",
                has_media=False,handoff_recovery_mode=None)
            req.update(changes or {})
            return SimpleNamespace(text=text,request=SimpleNamespace(**req),
                submitted_user_message_id="user",
                conversation=SimpleNamespace(conversation_id="main",
                    message_id="assistant",finish_reason="stop"))
        return patch.object(BrowserlessHTTPClient,"send",fake)

    def test_only_current_owner_text_and_exact_existing_chat(self):
        with self.send():
            self.assertEqual(self.lane.reply(self.message,4),"hello ＠ragna")
        self.assertEqual(len(self.calls),1)
        prompt=self.calls[0][1]
        self.assertTrue(prompt.endswith(self.message["text"]))
        self.assertNotIn("history",prompt.lower())
        self.assertNotIn("media",self.calls[0][2])
        self.permitted.assert_called_with(4)

    def test_factory_personality_plain_text_and_optional_trailer(self):
        text="Я передам поручение."
        with self.send(text=text):
            result=self.lane.reply(self.message,4,factory_projects={"demo":"owner/demo"},
                factory_token="current-token",factory_context="Host activity: running")
        self.assertEqual(result,text)
        prompt=self.calls[-1][1]
        self.assertIn("ordinary conversation",prompt)
        self.assertIn("current-token",prompt)
        self.assertIn("Host activity: running",prompt)
        self.assertIn("web search, GitHub inspection",prompt)
        self.assertNotIn("Do not call connectors",prompt)
        self.assertTrue(prompt.endswith(self.message["text"]))

    def test_private_idle_attention_claim_before_dispatch_and_no_owner_impersonation(self):
        event=dict(kind="direct_text_mention",authority="none",dispatch_allowed=False,
                   text_excerpt="@kymuco review")
        claim=Mock(return_value=True)
        with self.send(text="I should review this.") as ignored:
            self.assertEqual(self.lane.attend(event,4,claim=claim,idle=lambda:True),
                             "I should review this.")
        claim.assert_called_once()
        prompt=self.calls[-1][1]
        self.assertIn("private idle attention",prompt)
        self.assertIn("no new owner request",prompt)
        self.assertIn("Do not call tools",prompt)
        self.assertNotIn("Owner message:",prompt)
        with self.send():
            self.assertIsNone(self.lane.attend(event,4,claim=lambda:False,idle=lambda:True))
            self.assertIsNone(self.lane.attend(event,4,claim=claim,idle=lambda:False))
        self.assertEqual(len(self.calls),1)

    def test_host_idle_attention_skips_active_work_and_never_dispatches_factory(self):
        event=dict(kind="direct_text_mention",authority="none",dispatch_allowed=False,
                   repository="owner/demo",text_excerpt="@kymuco review")
        workers=SimpleNamespace(factory_enabled=True,projects={"demo":"owner/demo"},
                                allowed=Mock(return_value=True))
        work=SimpleNamespace(ACTIVE={"running"},admission_snapshot=Mock(return_value={"status":"running"}))
        store=SimpleNamespace(repositories=("owner/demo",),
            pending_idle_attention=Mock(return_value=[event]),
            claim_idle_attention=Mock(return_value=True),settle_idle_attention=Mock())
        host=SimpleNamespace(config=SimpleNamespace(factory_idle_attention=True),work=work,
            _gateway_runtime=SimpleNamespace(native_workers=workers,personality=self.lane),
            natural_collaboration=store,_run_permitted=self.permitted,
            control=SimpleNamespace(admit=lambda generation,fn:fn()),api=Mock(),
            _dispatch_native_action=Mock())
        with self.send(text="Consider the review privately."):
            AgentRelay._factory_idle_attention_once(host,4)
            store.pending_idle_attention.assert_not_called()
            work.admission_snapshot.return_value={"status":"completed"}
            AgentRelay._factory_idle_attention_once(host,4)
        self.assertEqual(len(self.calls),1)
        store.claim_idle_attention.assert_called_once()
        store.settle_idle_attention.assert_called_once_with(event,returned=True)
        host.api.call.assert_not_called()
        host._dispatch_native_action.assert_not_called()

    def test_peer_non_owner_forward_reply_and_attachment_never_reach_client(self):
        bad=[{**self.message,"from":dict(id=10,is_bot=True)},
             {**self.message,"from":dict(id=11,is_bot=False)},
             {**self.message,"chat":dict(id=-124,type="supergroup")},
             {**self.message,"text":"/execute@ragna start demo direct work"}]
        for key in ("forward_origin","reply_to_message","quote","via_bot",
                    "sender_chat","photo","document"):
            bad.append({**self.message,key:{}})
        with patch.object(BrowserlessHTTPClient,"send") as send:
            for msg in bad:
                self.assertFalse(self.lane.accepts(msg))
                with self.assertRaises(ValueError):
                    self.lane.reply(msg,4)
            send.assert_not_called()

    def test_no_retry_on_identity_mismatch_missing_ack_stop_or_control_marker(self):
        for opts in (dict(changes={"observed_model":"gpt-6-2"}),
                     dict(changes={"parent_message_id":"wrong"}),
                     dict(changes={"temporary":True}),dict(no_ack=True),
                     dict(text="[[handoff:other]]"),
                     dict(after_ack=lambda:self.permitted.configure_mock(return_value=False))):
            self.permitted.return_value=True
            with self.send(**opts),self.assertRaisesRegex(ValueError,"gateway_personality_unavailable"):
                self.lane.reply(self.message,4)
        self.assertEqual(len(self.calls),6)

    def test_host_routes_only_eligible_owner_and_no_fallback_on_failure(self):
        # Exact runtime/cognition types, without any network or task mutation.
        transport=object.__new__(GatewayCwaTransport)
        transport._client=object()
        cognition=GatewayCognition(transport)
        runtime=object.__new__(GatewayRuntime)
        runtime.personality=self.lane
        runtime.propose=transport
        h=SimpleNamespace(_gateway_runtime=runtime,_gateway_cognition=cognition,
            _run_permitted=self.permitted,config=SimpleNamespace(conversation_id="main",
                chat_id=-123,min_interval_seconds=0),
            last_send_time=0,agent_name="Ragna",bot_username="ragna",
            api=Mock(),group_context=Mock())
        h.group_context.recent_text.return_value="untrusted peer history"
        with self.send(),patch.object(GatewayCognition,"main_text") as temporary:
            AgentRelay._gateway_main_reply(h,self.message,4)
            temporary.assert_not_called()
            h.group_context.recent_text.assert_not_called()
            self.assertNotIn("untrusted peer history",self.calls[-1][1])
            self.assertEqual(h.api.call.call_args.args[1]["text"],"hello ＠ragna")
        h.api.reset_mock()
        with self.send(no_ack=True),patch.object(GatewayCognition,"main_text") as temporary:
            AgentRelay._gateway_main_reply(h,self.message,4)
            temporary.assert_not_called()
            h.api.call.assert_not_called()
        with patch.object(GatewayCognition,"main_text",return_value="temporary") as temporary:
            AgentRelay._gateway_main_reply(h,{**self.message,"reply_to_message":{}},4)
            temporary.assert_called_once()
            self.assertEqual(h.api.call.call_args.args[1]["text"],"temporary")

    def test_safe_pre_dispatch_diagnostic_never_logs_provider_body(self):
        secret="sensitive-provider-response-fixture"
        error=RequestError("conversation prepare rejected: status=403: "+secret,
            status_code=403,request_stage="conversation_prepare",body_preview=secret)
        with patch.object(BrowserlessHTTPClient,"send",side_effect=error) as send, \
                self.assertLogs("agentrelay",level="WARNING") as logs:
            with self.assertRaisesRegex(ValueError,"gateway_personality_unavailable"):
                self.lane.reply(self.message,4)
            self.assertEqual(send.call_count,1)
        report=" ".join(logs.output)
        self.assertIn("phase=pre_dispatch",report)
        self.assertIn("ack=no",report)
        self.assertIn("request_stage=conversation_prepare",report)
        self.assertIn("http=403",report)
        self.assertNotIn(secret,report)
        self.assertNotIn(self.message["text"],report)

    def test_ack_rejection_diagnostic_does_not_log_claim(self):
        claim=dict(source=dict(text=self.message["text"],owner=10,chat=-123,
            message_id=5,generation=4),catalog=[],claim_sha256="f"*64)
        reject=Mock(return_value=False)
        with self.send(), self.assertLogs("agentrelay",level="WARNING") as logs:
            with self.assertRaisesRegex(ValueError,"gateway_personality_unavailable"):
                self.lane.reply(self.message,4,natural_claim=claim,natural_ack=reject)
        reject.assert_called_once()
        report=" ".join(logs.output)
        self.assertIn("phase=dispatch_ack",report)
        self.assertIn("reason=natural_ack_denied",report)
        self.assertNotIn(claim["claim_sha256"],report)

    def test_configuration_is_opt_in_and_preserves_native_defaults(self):
        profile=dict(CWA_COGNITION_PROFILE="protected-cwa",GATEWAY_MODE="experimental",
                     GATEWAY_MODEL_PROVIDER="cwa")
        resolved=resolve_env_profile(profile)
        self.assertEqual((resolved["model"],resolved["effort"],resolved["cwa_decision_mode"]),
                         ("gpt-6-2-thinking","high","legacy"))
        for key,value in (("GATEWAY_MODE","off"),("GATEWAY_MODEL_PROVIDER","groq"),
                          ("CWA_DECISION_MODE","temporary-instant"),("CWA_MODEL","gpt-6")):
            with self.assertRaises(ValueError):
                resolve_env_profile({**profile,key:value})
        cfg=SimpleNamespace(agent_profile="ragna",work_enabled=True,work_executor="github",
            mission_execution_enabled=True,mission_cognition_enabled=True,action_mode="execute",
            work_ci_verify=True,action_auto_projects={"demo"},auth_file="auth.json",
            model="gpt-6-2-thinking",effort="high",allowed_user_ids=frozenset({10}),
            mission_allowed_user_ids=frozenset({10}),conversation_id="main",chat_id=-123)
        env=dict(GATEWAY_MODE="experimental",GATEWAY_EXPERIMENTAL_ACK="on",
            GATEWAY_SOURCE_EGRESS_ACK="on",GATEWAY_PROJECTS="demo=55",
            GATEWAY_MODEL_PROVIDER="cwa",GATEWAY_GITHUB_TOKEN_FILE="token",
            GATEWAY_TRUSTED_PERSONALITY_ACK="on")
        self.assertTrue(callable(factory_from_env(env,cfg)))
        for changes in ({"GATEWAY_MODE":"off"},{"GATEWAY_MODEL_PROVIDER":"groq"},
                        {"GATEWAY_TRUSTED_PERSONALITY_ACK":"yes"}):
            with self.assertRaises(ValueError):
                factory_from_env({**env,**changes},cfg)
        cfg.mission_allowed_user_ids=frozenset({11})
        with self.assertRaises(ValueError):
            factory_from_env(env,cfg)
