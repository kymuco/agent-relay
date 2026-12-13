"""Offline proposal HTTP and explicit bootstrap tests. No live credentials."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from threading import Event
from gateway_cwa import GatewayCwaTransport, BrowserlessHTTPClient
import io
import json

from gateway_model import ProposalTransport,ENDPOINTS,MAX_PROMPT_BYTES
from gateway_bootstrap import factory_from_env
from gateway_runtime import GatewayRuntime
from agent_events import EventJournal
from agent_control import ControlState
from mission_state import MissionStore


class ModelTests(TestCase):
    def response(self,**kw):
        message=dict(role="assistant",content='{"action":"stop"}')
        message.update(kw)
        return dict(choices=[dict(index=0,finish_reason="stop",message=message)])

    def transport(self,payload,provider="openai"):
        opener=Mock()
        opener.open.return_value=io.BytesIO(json.dumps(payload).encode())
        return ProposalTransport(provider,"test-model","k"*32,opener=opener),opener

    def test_fixed_endpoint_and_no_tool_definitions(self):
        for provider in ENDPOINTS:
            t,opener=self.transport(self.response(),provider)
            self.assertEqual(t("prompt"),'{"action":"stop"}')
            req=opener.open.call_args.args[0]
            self.assertEqual(req.full_url,ENDPOINTS[provider])
            body=json.loads(req.data)
            self.assertEqual(body["tool_choice"],"none")
            self.assertNotIn("tools",body)
            self.assertNotIn("functions",body)
            self.assertNotIn("k"*32,req.data.decode())
            self.assertEqual(body["messages"],[dict(role="user",content="prompt")])
            self.assertFalse(body["stream"])
            if provider=="openai":
                self.assertIs(body["store"],False)

    def test_reject_nontext_incomplete_and_tool_results(self):
        incomplete=self.response()
        incomplete["choices"][0]["finish_reason"]="length"
        for payload in (incomplete,self.response(tool_calls=[{"id":"x"}]),
                self.response(executed_tools=[{"type":"search"}]),self.response(content=None),
                self.response(refusal="no"),{"error":{"message":"private detail"}},{"choices":[]}):
            t,opener=self.transport(payload)
            with self.assertRaisesRegex(ValueError,"^gateway_model_response_unavailable$"):
                t("prompt")
            self.assertEqual(opener.open.call_count,1)

    def test_network_error_no_retry_and_oversize_no_call(self):
        t,opener=self.transport(self.response())
        opener.open.side_effect=OSError("secret detail")
        with self.assertRaisesRegex(ValueError,"^gateway_model_response_unavailable$"):
            t("prompt")
        self.assertEqual(opener.open.call_count,1)
        with self.assertRaises(ValueError):
            t("a"*(MAX_PROMPT_BYTES+1))
        self.assertEqual(opener.open.call_count,1)

    def test_arbitrary_endpoint_and_compound_disallowed(self):
        for provider,model in (("https://evil.invalid","x"),("groq","test-model"),
                               ("openai","groq/compound")):
            with self.assertRaises(ValueError):
                ProposalTransport(provider,model,"k"*32)


class BootstrapTests(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name)
        self.auth=root/"auth.json"
        self.auth.write_text(json.dumps(dict(accessToken="fixture",sessionToken="fixture")))
        self.token=root/"github.key"
        self.token.write_text("g"*32)
        self.repo=root/"repo"
        self.repo.mkdir()
        self.config=SimpleNamespace(agent_profile="ragna",work_enabled=True,
            work_executor="github",mission_execution_enabled=True,mission_cognition_enabled=True,
            action_mode="execute",work_ci_verify=True,action_auto_projects=frozenset({"demo"}),
            auth_file=str(self.auth),conversation_id="persistent-main")
        self.env=dict(GATEWAY_MODE="experimental",GATEWAY_EXPERIMENTAL_ACK="on",
            GATEWAY_SOURCE_EGRESS_ACK="on",GATEWAY_PROJECTS="demo=55",GATEWAY_MODEL_PROVIDER="cwa",
            GATEWAY_GITHUB_TOKEN_FILE=str(self.token))
        journal=EventJournal(root/"events.sqlite3","bot-5")
        self.host=SimpleNamespace(missions=MissionStore(journal),events=journal,
            control=ControlState(str(root/"control.json")),
            work_projects={"demo":self.repo},work_repos={"demo":"owner/repo"},
            _shutdown=Event())

    def test_default_off_and_explicit_acks(self):
        self.assertIsNone(factory_from_env({},self.config))
        for name in ("GATEWAY_SOURCE_EGRESS_ACK","GATEWAY_EXPERIMENTAL_ACK"):
            with self.assertRaises(ValueError):
                factory_from_env({**self.env,name:"off"},self.config)

    def test_explicit_native_bootstrap_preserves_existing_gates(self):
        native={"AGENTRELAY_EXECUTION_MODE":"native"}
        with patch.object(BrowserlessHTTPClient,"__init__") as init:
            self.assertIsNone(factory_from_env(native,self.config))
            with self.assertRaisesRegex(ValueError,"native_execution_gateway_conflict"):
                factory_from_env({**self.env,**native},self.config)
            with self.assertRaisesRegex(ValueError,"gateway_agency_requires_cwa_gateway"):
                factory_from_env({**native,"GATEWAY_AGENCY_ACK":"on"},self.config)
            init.assert_not_called()

    def test_native_worker_pool_constructs_without_managed_runtime(self):
        from github_work import ChatRegistry
        from gateway_trusted_workers import TrustedNativeWorkers
        developer_auth = Path(self.tmp.name) / "developer.json"
        developer_auth.write_text(self.auth.read_text())
        registry = ChatRegistry(str(Path(self.tmp.name) / "native-chats.json"),
                                main_id="persistent-main")
        self.token.unlink()
        with patch.object(BrowserlessHTTPClient, "__init__", return_value=None) as init, \
                patch.object(BrowserlessHTTPClient, "send") as send, \
                patch("gateway_bootstrap.GitHubMutationAdapter") as mutation, \
                patch.object(GatewayCwaTransport, "__init__") as proposal:
            workers = TrustedNativeWorkers.from_auth_files(
                self.auth, developer_auth, registry, {"native": "owner/native"},
                frozenset({10}), factory_enabled=True,
                parallel_lanes=("developer-01",))
            self.assertEqual([c.kwargs["auth_file"] for c in init.call_args_list],
                [str(self.auth), str(developer_auth), str(developer_auth)])
            send.assert_not_called()
            mutation.assert_not_called()
            proposal.assert_not_called()
        self.assertIs(type(workers), TrustedNativeWorkers)
        self.assertTrue(workers.factory_enabled)
        self.assertEqual(set(workers.clients), {"coordinator", "developer", "developer-01"})
        self.assertEqual(len({id(c) for c in workers.clients.values()}), 3)
        self.assertEqual(dict(workers.projects), {"native": "owner/native"})
        self.assertEqual(workers.owners, frozenset({10}))
        self.assertIs(workers.registry, registry)
        self.assertEqual(registry.registered(), {})

    def test_native_worker_pool_requires_both_auth_files_before_clients(self):
        from github_work import ChatRegistry
        from gateway_trusted_workers import TrustedNativeWorkers
        registry = ChatRegistry(str(Path(self.tmp.name) / "native-chats.json"),
                                main_id="persistent-main")
        missing = Path(self.tmp.name) / "missing.json"
        with patch.object(BrowserlessHTTPClient, "__init__") as init:
            for main, dev in ((missing, self.auth), (self.auth, missing)):
                with self.subTest(main_available=main.exists()), self.assertRaises(ValueError):
                    TrustedNativeWorkers.from_auth_files(
                        main, dev, registry, {"native": "owner/native"},
                        frozenset({10}), factory_enabled=True)
            init.assert_not_called()

    def test_native_worker_pool_rejects_parallel_without_factory(self):
        from github_work import ChatRegistry
        from gateway_trusted_workers import TrustedNativeWorkers
        registry = ChatRegistry(str(Path(self.tmp.name) / "native-chats.json"),
                                main_id="persistent-main")
        with patch.object(BrowserlessHTTPClient, "__init__") as init:
            with self.assertRaisesRegex(ValueError, "trusted_native_parallel_requires_factory"):
                TrustedNativeWorkers.from_auth_files(
                    self.auth, self.auth, registry, {"native": "owner/native"},
                    frozenset({10}), parallel_lanes=("developer-01",))
            init.assert_not_called()

    def test_configured_runtime_no_network(self):
        with patch.object(BrowserlessHTTPClient,"__init__",return_value=None) as init, \
                patch.object(BrowserlessHTTPClient,"send") as send:
            runtime=factory_from_env(self.env,self.config)(self.host)
            init.assert_called_once_with(auth_file=str(self.auth.resolve()))
            send.assert_not_called()
        self.assertIs(type(runtime),GatewayRuntime)
        self.assertIs(type(runtime.propose),GatewayCwaTransport)
        self.assertEqual(runtime.projects["demo"],("owner/repo",55))
        self.assertFalse(runtime.selects("other"))

    def test_invalid_alias_and_repository_alias_bypass(self):
        with self.assertRaises(ValueError):
            factory_from_env({**self.env,"GATEWAY_PROJECTS":"demo=55,demo=56"},self.config)
        self.host.work_repos["other"]="OWNER/REPO"
        with self.assertRaisesRegex(ValueError,"gateway_repository_alias_bypass"):
            factory_from_env(self.env,self.config)(self.host)

    def test_secrets_separate_and_outside_workspace(self):
        for key in ("GATEWAY_MODEL","GATEWAY_MODEL_KEY_FILE"):
            with self.assertRaisesRegex(ValueError,"gateway_cwa_uses_fixed_profiles_no_model_key"):
                factory_from_env({**self.env,key:str(self.token)},self.config)
        bad=self.repo/"secret"
        bad.write_text("m"*32)
        with self.assertRaises(ValueError):
            factory_from_env({**self.env,"GATEWAY_GITHUB_TOKEN_FILE":str(bad)},self.config)(self.host)
        with self.assertRaisesRegex(ValueError,"gateway_separate_credentials_required"):
            factory_from_env(self.env,SimpleNamespace(**{**vars(self.config),"auth_file":str(self.token)}))(self.host)

    def test_retired_providers_denied_before_credentials_or_network(self):
        with patch.object(BrowserlessHTTPClient,"__init__") as init:
            for provider in ("groq","openai","","other"):
                with self.assertRaisesRegex(ValueError,"gateway_cwa_provider_required"):
                    factory_from_env({**self.env,"GATEWAY_MODEL_PROVIDER":provider,
                        "GATEWAY_MODEL":"test-model","GATEWAY_MODEL_KEY_FILE":"legacy.key"},self.config)
            init.assert_not_called()

    def test_no_ci_or_mission_execution_denied(self):
        self.config.work_ci_verify=False
        with self.assertRaises(ValueError):
            factory_from_env(self.env,self.config)


    def test_pa01d_agency_requires_explicit_ack_and_complete_config(self):
        with self.assertRaisesRegex(ValueError,"gateway_agency_requires_cwa_gateway"):
            factory_from_env({"GATEWAY_AGENCY_ACK":"on"},self.config)
        with self.assertRaisesRegex(ValueError,"gateway_agency_ack_invalid"):
            factory_from_env({**self.env,"GATEWAY_AGENCY_ACK":"yes"},self.config)
        with self.assertRaisesRegex(ValueError,"gateway_agency_requires_project_runtime_and_settlement"):
            factory_from_env({**self.env,"GATEWAY_AGENCY_ACK":"on"},self.config)
        for k in ("project_agency_enabled","project_agency_runtime_enabled","project_agency_settlement_enabled"):
            setattr(self.config,k,True)
        with patch.object(BrowserlessHTTPClient,"__init__",return_value=None):
            runtime=factory_from_env({**self.env,"GATEWAY_AGENCY_ACK":"on"},self.config)(self.host)
            self.assertTrue(runtime.bridge.agency_enabled)
            default=factory_from_env(self.env,self.config)(self.host)
            self.assertFalse(default.bridge.agency_enabled)


class FactoryParallelPoolTests(TestCase):
    def test_parallel_capacity_and_names(self):
        from gateway_bootstrap import factory_parallel_lanes
        self.assertEqual(factory_parallel_lanes("0"),())
        self.assertEqual(factory_parallel_lanes("1"),("developer-01",))
        self.assertEqual(factory_parallel_lanes("8"),tuple(f"developer-{i:02d}" for i in range(1,9)))
        for raw in ("9","-1","1.0","",True,None,"08"):
            with self.assertRaisesRegex(ValueError,"factory_parallel_workers_invalid"):
                factory_parallel_lanes(raw)
