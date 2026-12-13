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

    def exercise_ci(self, status, *, enabled=True, malformed=False, stop=False, deferred=False):
        import json
        from types import SimpleNamespace

        app = self.start(replace(self.cfg, native_ci_fallback=enabled,
                                 native_ci_wait=deferred, work_ci_wait_seconds=0))
        app._start_managed_thread = lambda thread: thread.run()
        workers = standalone_workers(app)
        calls = []
        sha = 'a' * 40
        repo = 'owner/sandbox'
        observation = dict(status=status, commit_sha=sha,
                           run_ids=[42] if status in ('passed', 'pending') else [],
                           run_count=1 if status in ('passed', 'pending') else 0,
                           observed_at='2026-12-13T06:38:07+00:00')
        if status == 'unavailable':
            observation.update(unavailable_reason='rate_limit_exhausted',
                               retry_not_before=None)

        def fake_send(client, prompt, **kw):
            self.assertIs(client, workers.developer)
            cid = kw['conversation']
            returned = cid or 'native-developer-test'
            calls.append((cid, prompt))
            self.assertEqual(kw['reasoning_effort'], 'high')
            kw['on_dispatch_identity'](dict(conversation_id=cid,
                parent_message_id='parent', user_message_id='user', temporary=False))
            target = dict(repository=repo, branch=app.work.record['branch'],
                          commit_sha=sha)
            if len(calls) == 1:
                body = dict(target, status='ready', summary='fixture changed',
                            verification=dict(route='cloud', reason='CI required'))
            else:
                self.assertEqual(cid, 'native-developer-test')
                self.assertIn('native CI observation only', prompt)
                self.assertIn('No writes', prompt)
                self.assertIn('kymuco', prompt)
                self.assertIn(sha, prompt)
                body = dict(target, status='passed', run_ids=[42])
                if malformed:
                    body['commit_sha'] = 'f' * 40
                if stop:
                    app.control.stop()
                    app.work.stop()
            return SimpleNamespace(text=json.dumps(body),
                submitted_user_message_id='user',
                request=SimpleNamespace(conversation_id=cid, parent_message_id='parent',
                    requested_model='gpt-6-2-thinking', sent_model='gpt-6-2-thinking',
                    observed_model='gpt-6-2-thinking', requested_reasoning_effort='high',
                    sent_reasoning_effort='extended', observed_reasoning_effort='extended',
                    temporary=False, is_continuation=cid is not None, has_media=False,
                    handoff_recovery_mode=None),
                conversation=SimpleNamespace(conversation_id=returned,
                    message_id='assistant', finish_reason='stop'))

        msg = {'chat': {'id': -123, 'type': 'supergroup'}, 'message_id': 17,
               'from': {'id': 10, 'is_bot': False},
               'text': '/execute@RagnaBot start demo direct fix the fixture'}
        with patch.object(BrowserlessHTTPClient, 'send', fake_send), \
             patch('agent_relay.verify_remote_branch', return_value=True), \
             patch('agent_relay.observe_ci', return_value=observation) as observe:
            app._handle_explicit_action(7, msg, app.control.generation())
            observe.assert_called_once()
            app._handle_explicit_action(7, msg, app.control.generation())
            observe.assert_called_once()
        self.assertEqual(app.work.feedback_snapshot(1)['id'], 1)
        self.assertEqual(workers.registry.get('developer'), 'native-developer-test')
        if deferred:
            return app.work.feedback_snapshot(1), calls, app
        return app.work.feedback_snapshot(1), calls

    def test_rate_limit_uses_same_developer_once_and_preserves_host_evidence(self):
        snap, calls = self.exercise_ci('unavailable')
        self.assertEqual(len(calls), 2)
        self.assertIsNone(calls[0][0])
        self.assertEqual(calls[1][0], 'native-developer-test')
        self.assertEqual(snap['status'], 'needs_review')
        self.assertEqual(snap['result']['ci']['status'], 'unavailable')
        self.assertEqual(snap['result']['native_ci_report']['status'], 'passed')
        self.assertEqual(snap['result']['native_ci_report']['provenance'],
                         'developer_reported_only')

    def test_successful_host_ci_never_calls_fallback(self):
        snap, calls = self.exercise_ci('passed')
        self.assertEqual(len(calls), 1)
        self.assertEqual(snap['status'], 'completed')
        self.assertNotIn('native_ci_report', snap['result'])

    def test_pending_host_ci_never_calls_fallback(self):
        snap, calls = self.exercise_ci('pending')
        self.assertEqual(len(calls), 1)
        self.assertEqual(snap['status'], 'needs_review')
        self.assertNotIn('native_ci_report', snap['result'])

    def test_disabled_fallback_never_calls_model_again(self):
        snap, calls = self.exercise_ci('unavailable', enabled=False)
        self.assertEqual(len(calls), 1)
        self.assertEqual(snap['result']['ci']['status'], 'unavailable')
        self.assertNotIn('native_ci_report', snap['result'])

    def test_mismatched_native_report_is_not_persisted_or_retried(self):
        snap, calls = self.exercise_ci('unavailable', malformed=True)
        self.assertEqual(len(calls), 2)
        self.assertEqual(snap['status'], 'needs_review')
        self.assertNotIn('native_ci_report', snap['result'])

    def test_stop_during_fallback_prevents_result_acceptance(self):
        snap, calls = self.exercise_ci('unavailable', stop=True)
        self.assertEqual(len(calls), 2)
        self.assertEqual(snap['status'], 'stopped')
        self.assertNotIn('native_ci_report', snap['result'])

    def test_deferred_ci_restarts_without_developer_and_latches_new_evidence(self):
        import time
        from datetime import datetime, timezone, timedelta
        from contextlib import closing
        from work_ci_reobservation import bind_event
        from agent_events import AssessmentWaits

        snap, calls, app = self.exercise_ci('pending', deferred=True)
        self.assertEqual(len(calls), 1)
        self.assertFalse(app._native_worker_lock.locked())
        sha = snap['result']['commit_sha']
        with closing(app.events._connect()) as db:
            binding = bind_event(db, app.events.agent_id, 1, 'owner/sandbox', sha)
        self.assertEqual(AssessmentWaits(app.events).read(binding)['phase'], 'waiting')
        cfg = replace(self.cfg, native_ci_wait=True, work_ci_wait_seconds=0)
        self.assertTrue(app.shutdown())
        restored = self.start(cfg)
        restored._start_managed_thread = lambda thread: thread.run()
        terminal = dict(status='passed', commit_sha=sha, run_ids=[42], run_count=1,
            observed_at=(datetime.now(timezone.utc)+timedelta(seconds=2)).isoformat(timespec='seconds'))
        with patch.object(BrowserlessHTTPClient,'send') as send, \
             patch('agent_relay.observe_ci',return_value=terminal) as observe, \
             patch('agent_relay.time.time',return_value=time.time()+120):
            restored._tick_native_ci_wait()
            restored._tick_native_ci_wait()
            observe.assert_called_once()
            self.assertEqual(observe.call_args.args, ('owner/sandbox',binding['branch'],sha))
            self.assertEqual(observe.call_args.kwargs['wait_seconds'],0)
            send.assert_not_called()
        row = AssessmentWaits(restored.events).read(binding)
        self.assertEqual(row['phase'],'ready')
        self.assertEqual(row['ci'],terminal)
        self.assertEqual(restored.work.feedback_snapshot(1),snap)

    def test_deferred_ci_stop_resume_does_not_reactivate_old_wait(self):
        import time
        snap, calls, app = self.exercise_ci('pending', deferred=True)
        self.assertTrue(app.control.stop())
        self.assertTrue(app.control.resume())
        with patch('agent_relay.observe_ci') as observe, \
             patch.object(BrowserlessHTTPClient,'send') as send, \
             patch('agent_relay.time.time',return_value=time.time()+120):
            app._tick_native_ci_wait()
            observe.assert_not_called()
            send.assert_not_called()
        self.assertEqual(app.work.feedback_snapshot(1),snap)

    def test_deferred_ci_requires_standalone_opt_in(self):
        with self.assertRaisesRegex(ValueError,'native_ci_wait_requires_standalone_workers'):
            self.start(replace(self.cfg,native_ci_wait=True),native=False)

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
