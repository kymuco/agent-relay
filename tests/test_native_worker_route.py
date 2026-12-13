"""NCD-01d: offline Host startup and explicit Native direct admission."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch
from threading import Event
from agent_relay import AgentRelay
from gateway_cwa import BrowserlessHTTPClient
from gateway_runtime import GatewayRuntime
from gateway_trusted_workers import TrustedNativeWorkers
from native_worker_route import factory_from_env, standalone_workers
import test_agent_profile as fixture


class NativeDirectHostTests(TestCase):
    def setUp(self):
        self.f = fixture.ProfilesTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.cfg = self.f.config(
            natural_work_enabled=False, work_live_progress=False,
            action_mode="execute", action_execute_ack=True,
            action_observe_read_only_ack=True,
            action_auto_projects=frozenset({"demo"}),
            mission_allowed_user_ids=frozenset({10}), work_github_login="kymuco",
            work_ci_verify=True, model="gpt-6-2-thinking", effort="high")
        self.env = {"AGENTRELAY_EXECUTION_MODE": "native", "NATIVE_WORKERS_ACK": "on"}
        self.api = Mock()
        self.api.call.return_value = {"id": 5, "username": "RagnaBot"}

    def start(self, cfg=None, *, native=True, gateway=None):
        cfg = cfg or self.cfg
        factory = factory_from_env(self.env, cfg) if native else None
        with patch.object(BrowserlessHTTPClient, "__init__", return_value=None):
            app = AgentRelay(cfg, self.api, BrowserlessHTTPClient(),
                BrowserlessHTTPClient(), BrowserlessHTTPClient(),
                gateway_factory=gateway, native_worker_factory=factory)
        self.addCleanup(app.shutdown)
        return app

    def test_explicit_opt_in_and_invalid_config(self):
        self.assertIsNone(factory_from_env({}, self.cfg))
        for env in ({"NATIVE_WORKERS_ACK": "on"},
                    {**self.env, "GATEWAY_MODE": "experimental"},
                    {**self.env, "NATIVE_WORKERS_ACK": "typo"}):
            with self.subTest(env=env), self.assertRaises(ValueError):
                factory_from_env(env, self.cfg)
        for cfg in (replace(self.cfg, work_ci_verify=False),
                    replace(self.cfg, mission_allowed_user_ids=frozenset()),
                    replace(self.cfg, factory_continuous=True),
                    replace(self.cfg, collaboration_enabled=True),
                    replace(self.cfg, natural_work_enabled=True),
                    replace(self.cfg, mission_execution_enabled=True)):
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                factory_from_env(self.env, cfg)

    def test_host_starts_without_gateway_and_reuses_existing_clients(self):
        with patch.object(BrowserlessHTTPClient, "send") as send:
            app = self.start()
            workers = standalone_workers(app)
            self.assertIs(type(workers), TrustedNativeWorkers)
            self.assertIsNone(app._gateway_runtime)
            self.assertFalse(app._gateway_cwa_blocked)
            self.assertIs(workers.coordinator, app._background.coordinator)
            self.assertIs(workers.developer, app._background.developer)
            self.assertEqual(dict(workers.projects), {"demo": "owner/sandbox"})
            self.assertEqual(workers.registry.registered(), {})
            send.assert_not_called()

    def test_direct_owner_admission_reuses_host_claim_without_model(self):
        app = self.start()
        app._start_managed_thread = lambda thread: thread.run()
        app._run_github_work = Mock()
        msg = {"chat": {"id": -123, "type": "supergroup"}, "message_id": 17,
               "from": {"id": 10, "is_bot": False},
               "text": "/execute@RagnaBot start demo direct fix the fixture"}
        with patch.object(BrowserlessHTTPClient, "send") as send:
            app._handle_explicit_action(7, msg, app.control.generation())
            app._handle_explicit_action(7, msg, app.control.generation())
            send.assert_not_called()
        app._run_github_work.assert_called_once()
        call = app._run_github_work.call_args
        admission = call.kwargs["native_admission"]
        self.assertFalse(admission.factory)
        self.assertEqual(admission.request, msg["text"])
        self.assertEqual(call.kwargs["delegation"], "direct")
        work_id, project, task = call.args[0]
        workers = standalone_workers(app)
        runner = workers.background(app, admission, work_id=work_id,
            project=project, repo="owner/sandbox", task=task,
            generation=call.args[1], branch=call.kwargs["branch"],
            delegation="direct", human_request=msg["text"], permitted=lambda: True)
        self.assertIs(runner.developer, workers.developer)
        self.assertFalse(runner.native_activity)

    def test_standalone_rejects_coordinated_and_non_owner(self):
        app = self.start()
        app._start_managed_thread = lambda thread: thread.run()
        app._run_github_work = Mock()
        msg = {"chat": {"id": -123, "type": "supergroup"}, "message_id": 17,
               "from": {"id": 10, "is_bot": False},
               "text": "/execute@RagnaBot start demo coordinated fix"}
        app._handle_explicit_action(7, msg, app.control.generation())
        msg = {**msg, "message_id": 18, "from": {"id": 11, "is_bot": False},
               "text": "/execute@RagnaBot start demo direct fix"}
        app._handle_explicit_action(8, msg, app.control.generation())
        app._run_github_work.assert_not_called()

    def test_protected_history_and_mixed_runtime_still_block_startup(self):
        def gateway(host):
            bridge = Mock(store=host.missions)
            return GatewayRuntime(bridge, Mock(bridge=bridge), Mock(), Mock(),
                                  {"demo": ("owner/sandbox", 55)})
        with self.assertRaises(ValueError):
            self.start(gateway=gateway)
        app = self.start(native=False, gateway=gateway)
        app.shutdown()
        with self.assertRaisesRegex(ValueError, "gateway_route_required_on_restart"):
            self.start()
