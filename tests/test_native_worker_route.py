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

    def exercise_ci(self, status, *, enabled=True, malformed=False, stop=False, deferred=False, assess=False, repair=False, autonomous=False):
        import json
        from types import SimpleNamespace

        app = self.start(replace(self.cfg, native_ci_fallback=enabled,
                                 native_ci_wait=deferred, native_goal_assess=assess,
                                 native_activity_contexts=repair or autonomous,native_successor=repair,
                                 work_ci_wait_seconds=0))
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
               'text': '/execute@RagnaBot start demo direct '+
                       ('[native-autonomous] ' if autonomous else '[repair-once] ' if repair else '')+'fix the fixture'}
        with patch.object(BrowserlessHTTPClient, 'send', fake_send), \
             patch('agent_relay.verify_remote_branch', return_value=True), \
             patch('agent_relay.observe_ci', return_value=observation) as observe:
            app._handle_explicit_action(7, msg, app.control.generation())
            observe.assert_called_once()
            app._handle_explicit_action(7, msg, app.control.generation())
            observe.assert_called_once()
        self.assertEqual(app.work.feedback_snapshot(1)['id'], 1)
        from github_work import activity_lane
        lane=activity_lane(app.work.feedback_snapshot(1)['branch']) if repair or autonomous else 'developer'
        self.assertEqual(workers.registry.get(lane), 'native-developer-test')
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

    def ready_assessment(self, *, repair=False, autonomous=False):
        import time
        from datetime import datetime, timezone, timedelta
        from contextlib import closing
        from work_ci_reobservation import bind_event

        snap,calls,app=self.exercise_ci('pending',deferred=True,assess=True,repair=repair,autonomous=autonomous)
        self.assertEqual(len(calls),1)
        sha=snap['result']['commit_sha']
        with closing(app.events._connect()) as db:
            binding=bind_event(db,app.events.agent_id,1,'owner/sandbox',sha)
        self.assertEqual(app._assessment_waits.assessment_result(binding)['phase'],'waiting')
        self.assertTrue(app.shutdown())
        app=self.start(replace(self.cfg,native_ci_wait=True,native_goal_assess=True,
                               native_activity_contexts=repair or autonomous,native_successor=repair,
                               work_ci_wait_seconds=0))
        app._start_managed_thread=lambda thread:thread.run()
        terminal=dict(status='failed' if repair else 'passed',commit_sha=sha,run_ids=[42],run_count=1,
            observed_at=(datetime.now(timezone.utc)+timedelta(seconds=2)).isoformat(timespec='seconds'))
        with patch('agent_relay.observe_ci',return_value=terminal) as observe, \
             patch('agent_relay.time.time',return_value=time.time()+120):
            app._tick_native_ci_wait()
            observe.assert_called_once()
        self.assertEqual(app._assessment_waits.assessment_result(binding)['phase'],'ready')
        return app,binding,snap

    def native_answer(self, app, binding, calls, decisions):
        import json
        from types import SimpleNamespace
        def answer(client,prompt,**kw):
            workers=standalone_workers(app)
            self.assertIs(client,workers.developer)
            self.assertIsNone(app._gateway_runtime)
            self.assertEqual(kw['conversation'],'native-developer-test')
            self.assertIn('Native autonomous activity',prompt)
            self.assertIn('fix the fixture',prompt)
            self.assertIn(binding['branch'],prompt)
            self.assertIn('native tools',prompt)
            self.assertNotIn('Do not call tools',prompt)
            self.assertNotIn('ONE repair turn only',prompt)
            self.assertTrue(kw['verify_final_text'])
            n=len(calls)+1
            parent='assistant' if n==1 else 'native-assistant-'+str(n-1)
            uid='native-user-'+str(n)
            kw['on_dispatch_identity'](dict(conversation_id=kw['conversation'],
                parent_message_id=parent,user_message_id=uid,temporary=False))
            calls.append(prompt)
            decision=decisions[n-1]
            if decision=='lost':
                raise OSError('unknown after dispatch identity')
            state='satisfied' if decision=='stop' else 'uncertain'
            body=dict(schema='agentrelay.native-judgment.v2',goal_state=state,
                decision=decision,reason='Observed useful evidence in the same conversation.',
                description='' if decision=='stop' else 'Investigate remaining gap',
                success_condition='' if decision=='stop' else 'Find relevant evidence',
                evidence_refs=['conversation'],stop_reason='achieved' if decision=='stop' else '')
            cid=kw['conversation']
            return SimpleNamespace(text=json.dumps(body),submitted_user_message_id=uid,
                request=SimpleNamespace(conversation_id=cid,parent_message_id=parent,
                    requested_model='gpt-6-2-thinking',sent_model='gpt-6-2-thinking',
                    observed_model='gpt-6-2-thinking',requested_reasoning_effort='high',
                    sent_reasoning_effort='extended',observed_reasoning_effort='extended',
                    temporary=False,is_continuation=True,has_media=False,handoff_recovery_mode=None),
                conversation=SimpleNamespace(conversation_id=cid,message_id='native-assistant-'+str(n),
                                             finish_reason='stop'))
        return answer

    def native_history(self,app,binding):
        from native_judgment_history import JudgmentHistory
        return JudgmentHistory(app._assessment_waits,app.control).read(
            binding,app.control.generation(),allowed=app._native_goal_assessment_scope)

    def test_native_autonomous_continues_with_green_ci_and_no_new_ci(self):
        app,binding,snap=self.ready_assessment(autonomous=True)
        calls=[]
        with patch.object(BrowserlessHTTPClient,'send',
                self.native_answer(app,binding,calls,['continue','continue','stop'])), \
             patch('agent_relay.observe_ci') as observe:
            for _ in range(5):
                app._tick_native_goal_assessment()
            observe.assert_not_called()
        self.assertEqual(len(calls),3)
        view=self.native_history(app,binding)
        self.assertEqual(view['count'],3)
        self.assertEqual(view['judgment']['decision'],'stop')
        self.assertFalse(view['semantic_certification'])
        self.assertEqual(app.work.feedback_snapshot(1),snap)
        self.assertIsNone(app._assessment_waits.assessment_result(binding)['report'])
        self.assertFalse(app._native_worker_lock.locked())

    def test_native_autonomous_wait_does_not_spin_or_fallback(self):
        app,binding,snap=self.ready_assessment(autonomous=True)
        calls=[]
        with patch.object(BrowserlessHTTPClient,'send',
                self.native_answer(app,binding,calls,['wait'])):
            for _ in range(3):
                app._tick_native_goal_assessment()
                app._tick_native_successor()
        self.assertEqual(len(calls),1)
        self.assertEqual(self.native_history(app,binding)['judgment']['decision'],'wait')

    def test_native_autonomous_unknown_ack_not_replayed_after_restart(self):
        app,binding,snap=self.ready_assessment(autonomous=True)
        calls=[]
        with patch.object(BrowserlessHTTPClient,'send',
                self.native_answer(app,binding,calls,['lost'])):
            app._tick_native_goal_assessment()
            app._tick_native_goal_assessment()
        self.assertEqual(len(calls),1)
        self.assertTrue(app.shutdown())
        app=self.start(replace(self.cfg,native_ci_wait=True,native_goal_assess=True,
                               native_activity_contexts=True,work_ci_wait_seconds=0))
        app._start_managed_thread=lambda thread:thread.run()
        with patch.object(BrowserlessHTTPClient,'send') as send:
            app._tick_native_goal_assessment()
            send.assert_not_called()
        from native_judgment_history import JudgmentHistory
        pending=JudgmentHistory(app._assessment_waits,app.control).pending_wake(
            binding,app.control.generation(),allowed=app._native_goal_assessment_scope)
        self.assertEqual(pending['phase'],'acknowledged_unknown')
        self.assertEqual(app.work.feedback_snapshot(1),snap)

    def test_native_autonomous_stop_revokes_continuation(self):
        app,binding,snap=self.ready_assessment(autonomous=True)
        calls=[]
        with patch.object(BrowserlessHTTPClient,'send',
                self.native_answer(app,binding,calls,['continue'])):
            app._tick_native_goal_assessment()
        self.assertTrue(app.control.stop())
        self.assertTrue(app.control.resume())
        with patch.object(BrowserlessHTTPClient,'send') as send:
            app._tick_native_goal_assessment()
            send.assert_not_called()

    def test_goal_assessment_resumes_same_chat_after_restart_once(self):
        import json
        from types import SimpleNamespace
        app,binding,snap=self.ready_assessment()
        workers=standalone_workers(app)
        def answer(client,prompt,**kw):
            self.assertIs(client,workers.developer)
            self.assertEqual(kw['conversation'],'native-developer-test')
            self.assertIn('fix the fixture',prompt)
            self.assertIn('Do not call tools',prompt)
            self.assertIn(binding['commit_sha'],prompt)
            kw['on_dispatch_identity'](dict(conversation_id=kw['conversation'],
                parent_message_id='assessment-parent',user_message_id='assessment-user',temporary=False))
            cid=kw['conversation']
            return SimpleNamespace(text=json.dumps(dict(event_id=binding['event_id'],
                    commit_sha=binding['commit_sha'],goal_state='satisfied',reason='Observed CI supports the change.')),
                submitted_user_message_id='assessment-user',
                request=SimpleNamespace(conversation_id=cid,parent_message_id='assessment-parent',
                    requested_model='gpt-6-2-thinking',sent_model='gpt-6-2-thinking',
                    observed_model='gpt-6-2-thinking',requested_reasoning_effort='high',
                    sent_reasoning_effort='extended',observed_reasoning_effort='extended',
                    temporary=False,is_continuation=True,has_media=False,handoff_recovery_mode=None),
                conversation=SimpleNamespace(conversation_id=cid,message_id='assessment-assistant',
                                             finish_reason='stop'))
        sends=[]
        def observed(client,prompt,**kw):
            sends.append(prompt)
            return answer(client,prompt,**kw)
        with patch.object(BrowserlessHTTPClient,'send',observed):
            app._tick_native_goal_assessment()
            app._tick_native_goal_assessment()
        self.assertEqual(len(sends),1)
        result=app._assessment_waits.assessment_result(binding)
        self.assertEqual(result['phase'],'returned')
        self.assertEqual(result['report']['goal_state'],'satisfied')
        self.assertEqual(result['report']['provenance'],'developer_reported_only')
        self.assertFalse(result['semantic_certification'])
        self.assertEqual(app.work.feedback_snapshot(1),snap)
        self.assertFalse(app._native_worker_lock.locked())

    def test_goal_assessment_does_not_use_replaced_work_context(self):
        app,binding,snap=self.ready_assessment()
        self.assertIsNotNone(app.work.start('demo',task='different task',repository='owner/sandbox'))
        with patch.object(BrowserlessHTTPClient,'send') as send:
            app._tick_native_goal_assessment()
            send.assert_not_called()
        self.assertEqual(app._assessment_waits.assessment_result(binding)['phase'],'ready')

    def test_goal_assessment_ambiguous_transport_is_not_replayed(self):
        app,binding,snap=self.ready_assessment()
        with patch.object(BrowserlessHTTPClient,'send',side_effect=OSError('ambiguous transport')) as send:
            app._tick_native_goal_assessment()
            app._tick_native_goal_assessment()
            send.assert_called_once()
        self.assertEqual(app._assessment_waits.assessment_result(binding)['phase'],'unknown')
        self.assertEqual(app.work.feedback_snapshot(1),snap)

    def test_native_successor_same_activity_one_repair_after_assessment(self):
        import json
        from types import SimpleNamespace
        app,binding,snap=self.ready_assessment(repair=True)
        workers=standalone_workers(app)
        base=binding['commit_sha']
        new='d'*40
        calls=[]
        def answer(client,prompt,**kw):
            self.assertIs(client,workers.developer)
            cid=kw['conversation']
            self.assertEqual(cid,'native-developer-test')
            self.assertIn(base,prompt)
            self.assertIn('fix the fixture',prompt)
            if 'assessment of existing result only' in prompt:
                calls.append('assessment')
                self.assertIn('Do not call tools',prompt)
                body=dict(event_id=binding['event_id'],commit_sha=base,
                    goal_state='not_satisfied',reason='CI failed.',
                    next_step=dict(decision='continue',description='Fix failing source boundary.',
                                   success_condition='Original test passes.'))
            else:
                calls.append('repair')
                self.assertIn('ONE repair turn only',prompt)
                self.assertIn('kymuco',prompt)
                body=dict(status='ready',repository=binding['repository'],branch=binding['branch'],
                          commit_sha=new,summary='Repaired source boundary.',
                          verification=dict(route='cloud',reason='Existing CI'))
            kw['on_dispatch_identity'](dict(conversation_id=cid,parent_message_id='parent',
                user_message_id='user',temporary=False))
            return SimpleNamespace(text=json.dumps(body),submitted_user_message_id='user',
                request=SimpleNamespace(conversation_id=cid,parent_message_id='parent',
                    requested_model='gpt-6-2-thinking',sent_model='gpt-6-2-thinking',
                    observed_model='gpt-6-2-thinking',requested_reasoning_effort='high',
                    sent_reasoning_effort='extended',observed_reasoning_effort='extended',
                    temporary=False,is_continuation=True,has_media=False,handoff_recovery_mode=None),
                conversation=SimpleNamespace(conversation_id=cid,message_id='assistant',
                                             finish_reason='stop'))
        def identity(repo,sha,**kw):
            return dict(sha=sha,tree=('e' if sha==base else 'f')*40,
                        parents=[] if sha==base else [base])
        def ci(repo,branch,sha,**kw):
            return dict(status='failed' if sha==base else 'pending',commit_sha=sha,
                        run_ids=[42],run_count=1,observed_at='2026-12-13T08:00:00+00:00')
        with patch.object(BrowserlessHTTPClient,'send',answer), \
             patch('agent_relay.verify_remote_branch',return_value=True) as head, \
             patch('agent_relay.read_commit_identity',side_effect=identity), \
             patch('agent_relay.observe_ci',side_effect=ci) as observe:
            app._tick_native_goal_assessment()
            app._tick_native_successor()
            app._tick_native_successor()
            self.assertEqual(head.call_count,2)
            self.assertEqual(observe.call_count,2)
        self.assertEqual(calls,['assessment','repair'])
        saved=app._assessment_waits.assessment_result(binding)
        self.assertEqual(saved['successor']['result']['status'],'verified_commit')
        self.assertEqual(saved['successor']['result']['commit_sha'],new)
        self.assertEqual(saved['successor']['result']['ci']['status'],'pending')
        self.assertFalse(saved['execution_authorized'])
        self.assertEqual(app.work.feedback_snapshot(1),snap)
        self.assertFalse(app._native_worker_lock.locked())

    def saved_child_closure(self, status='pending'):
        from datetime import datetime, timedelta
        app,binding,snap=self.ready_assessment(repair=True)
        waits=app._assessment_waits
        generation=app.control.generation()
        root=waits.reserve_assessment(generation,app._native_goal_assessment_scope)
        self.assertIsNotNone(root)
        self.assertTrue(waits.finish_assessment(root,dict(event_id=binding['event_id'],
            commit_sha=binding['commit_sha'],goal_state='not_satisfied',
            reason='CI failed.',provenance='developer_reported_only',
            next_step=dict(decision='continue',description='Repair the source boundary.',
                           success_condition='Original tests pass.'))))
        repair=waits.reserve_successor(generation,app._native_successor_scope)
        self.assertIsNotNone(repair)
        child='d'*40
        stamp=(datetime.fromisoformat(root['ci']['observed_at'])+
               timedelta(seconds=1)).isoformat(timespec='seconds')
        ci=dict(status=status,commit_sha=child,run_count=1,run_ids=[43],observed_at=stamp)
        self.assertTrue(waits.finish_successor(repair,dict(status='verified_commit',
                                                           commit_sha=child,ci=ci)))
        return app,binding,snap,ci

    def test_child_ci_resumes_original_native_activity_after_restart(self):
        import json
        import time
        from datetime import datetime, timedelta
        from types import SimpleNamespace
        app,binding,snap,pending=self.saved_child_closure()
        self.assertTrue(app.shutdown())
        app=self.start(replace(self.cfg,native_ci_wait=True,native_goal_assess=True,
                               native_activity_contexts=True,native_successor=True,
                               work_ci_wait_seconds=0))
        app._start_managed_thread=lambda thread:thread.run()
        workers=standalone_workers(app)
        child=pending['commit_sha']
        terminal=dict(pending,status='passed',observed_at=(
            datetime.fromisoformat(pending['observed_at'])+
            timedelta(seconds=1)).isoformat(timespec='seconds'))
        calls=[]
        def answer(client,prompt,**kw):
            calls.append(prompt)
            self.assertIs(client,workers.developer)
            cid=kw['conversation']
            self.assertEqual(cid,'native-developer-test')
            self.assertIn(binding['commit_sha'],prompt)
            self.assertIn(child,prompt)
            self.assertIn('fix the fixture',prompt)
            self.assertIn('Do not call tools',prompt)
            self.assertNotIn('ONE repair turn only',prompt)
            kw['on_dispatch_identity'](dict(conversation_id=cid,parent_message_id='parent',
                user_message_id='closure-user',temporary=False))
            body=dict(event_id=binding['event_id'],commit_sha=child,goal_state='satisfied',
                      reason='Child CI supports the original criterion.',
                      next_step=dict(decision='finish',description='',success_condition=''))
            return SimpleNamespace(text=json.dumps(body),submitted_user_message_id='closure-user',
                request=SimpleNamespace(conversation_id=cid,parent_message_id='parent',
                    requested_model='gpt-6-2-thinking',sent_model='gpt-6-2-thinking',
                    observed_model='gpt-6-2-thinking',requested_reasoning_effort='high',
                    sent_reasoning_effort='extended',observed_reasoning_effort='extended',
                    temporary=False,is_continuation=True,has_media=False,handoff_recovery_mode=None),
                conversation=SimpleNamespace(conversation_id=cid,message_id='closure-assistant',
                                             finish_reason='stop'))
        with patch.object(BrowserlessHTTPClient,'send',answer), \
             patch('agent_relay.observe_ci',return_value=terminal) as observe, \
             patch('agent_relay.time.time',return_value=time.time()+120):
            app._tick_native_goal_assessment()
            self.assertEqual(calls,[])
            app._tick_native_ci_wait()
            observe.assert_called_once()
            self.assertEqual(observe.call_args.args[:3],
                             (binding['repository'],binding['branch'],child))
            self.assertEqual(calls,[])
            self.assertFalse(app._native_worker_lock.locked())
            app._tick_native_goal_assessment()
            app._tick_native_goal_assessment()
            app._tick_native_successor()
            app._tick_native_ci_wait()
            self.assertEqual(observe.call_count,1)
        self.assertEqual(len(calls),1)
        result=app._assessment_waits.assessment_result(binding)
        self.assertEqual(result['report']['goal_state'],'not_satisfied')
        self.assertEqual(result['successor']['result']['ci'],pending)
        self.assertEqual(result['successor']['closure']['report']['commit_sha'],child)
        self.assertEqual(result['successor']['closure']['report']['goal_state'],'satisfied')
        self.assertFalse(result['semantic_certification'])
        self.assertFalse(result['execution_authorized'])
        self.assertFalse(result['task_status_changed'])
        self.assertEqual(app.work.feedback_snapshot(1),snap)

    def test_child_assessment_ambiguous_transport_is_not_replayed(self):
        app,binding,snap,terminal=self.saved_child_closure('passed')
        with patch.object(BrowserlessHTTPClient,'send',side_effect=OSError('ambiguous')) as send, \
             patch('agent_relay.observe_ci') as observe:
            app._tick_native_goal_assessment()
            app._tick_native_goal_assessment()
            app._tick_native_successor()
            send.assert_called_once()
            observe.assert_not_called()
        result=app._assessment_waits.assessment_result(binding)
        self.assertEqual(result['successor']['closure']['phase'],'unknown')
        self.assertIsNone(result['successor']['closure']['report'])
        self.assertEqual(app.work.feedback_snapshot(1),snap)
        self.assertFalse(app._native_worker_lock.locked())

    def test_child_closure_stop_prevents_poll_and_assessment(self):
        app,binding,snap,ci=self.saved_child_closure()
        self.assertTrue(app.control.stop())
        with patch.object(BrowserlessHTTPClient,'send') as send, \
             patch('agent_relay.observe_ci') as observe:
            app._tick_native_ci_wait()
            app._tick_native_goal_assessment()
            app._tick_native_successor()
            send.assert_not_called()
            observe.assert_not_called()
        self.assertEqual(app._assessment_waits.assessment_result(binding)
                         ['successor']['result']['ci'],ci)

    def test_native_private_activity_opt_in_without_project_agency(self):
        cfg=replace(self.cfg,native_ci_wait=True,native_goal_assess=True,
                    native_activity_contexts=True,native_successor=True,
                    project_private_activity_enabled=True)
        try:
            app=self.start(cfg)
        except ValueError as exc:
            self.fail('Native private read route unavailable: '+str(exc))
        self.assertFalse(app.config.project_agency_enabled)
        self.assertIsNotNone(standalone_workers(app))

    def native_private_message(self,text='/activity demo',owner=10,chat=None,kind='private',**extra):
        return dict(text=text,message_id=101,
                    chat=dict(id=owner if chat is None else chat,type=kind),
                    **{'from':dict(id=owner,is_bot=False)},**extra)

    def native_private_read(self,app,message=None):
        self.api.reset_mock()
        with patch.object(BrowserlessHTTPClient,'send') as send, \
             patch('agent_relay.observe_ci') as observe:
            self.assertTrue(app._handle_project_command(message or self.native_private_message()))
            send.assert_not_called()
            observe.assert_not_called()
        self.api.call.assert_called_once()
        method,payload=self.api.call.call_args.args
        self.assertEqual(method,'sendMessage')
        self.assertEqual(payload['chat_id'],(message or self.native_private_message())['from']['id'])
        self.assertTrue(payload['protect_content'])
        self.assertTrue(payload['link_preview_options']['is_disabled'])
        self.assertNotIn('parse_mode',payload)
        return payload['text']

    def test_native_private_pending_child_is_read_only_and_bounded(self):
        from contextlib import closing
        app,binding,snap,ci=self.saved_child_closure()
        # Isolate the read contract from the startup validation contract.
        app.config=replace(app.config,project_private_activity_enabled=True)
        with closing(app.events._connect()) as db:
            before=tuple(db.iterdump())
        reply=self.native_private_read(app)
        self.assertIn('demo',reply)
        self.assertIn('Ожидание проверки исправления',reply)
        for secret in (binding['event_id'],binding['branch'],binding['commit_sha'],
                       ci['commit_sha'],'native-developer-test','fix the fixture','CI failed.'):
            self.assertNotIn(secret,reply)
        with closing(app.events._connect()) as db:
            self.assertEqual(tuple(db.iterdump()),before)
        self.assertEqual(app.work.feedback_snapshot(1),snap)

    def test_native_private_returned_assessment_is_not_acceptance(self):
        app,binding,snap,ci=self.saved_child_closure('passed')
        waits=app._assessment_waits
        claim=waits.reserve_successor_assessment(app.control.generation(),lambda _:True)
        report=dict(event_id=binding['event_id'],commit_sha=ci['commit_sha'],
                    goal_state='satisfied',reason='PRIVATE_MODEL_REASON',
                    provenance='developer_reported_only',
                    next_step=dict(decision='finish',description='',success_condition=''))
        self.assertTrue(waits.finish_successor_assessment(claim,report))
        app.config=replace(app.config,project_private_activity_enabled=True)
        reply=self.native_private_read(app)
        self.assertIn('Оценка модели: цель достигнута',reply)
        self.assertIn('Результат не принят',reply)
        self.assertIn('текущее состояние неизвестно',reply)
        self.assertNotIn('PRIVATE_MODEL_REASON',reply)
        self.assertEqual(app.work.feedback_snapshot(1),snap)

    def test_native_private_stopped_history_never_claims_live_wait(self):
        app,binding,snap,ci=self.saved_child_closure()
        app.config=replace(app.config,project_private_activity_enabled=True)
        self.assertTrue(app.control.stop())
        reply=self.native_private_read(app)
        self.assertIn('Деятельность остановлена',reply)
        self.assertNotIn('Ожидание проверки исправления',reply)
        self.assertEqual(app.work.feedback_snapshot(1),snap)

    def test_native_private_read_never_discloses_to_peer_or_group(self):
        app,binding,snap,ci=self.saved_child_closure()
        self.assertTrue(app.shutdown())
        cfg=replace(self.cfg,native_ci_wait=True,native_goal_assess=True,
                    native_activity_contexts=True,native_successor=True,
                    allowed_user_ids=frozenset({10,11}),work_allowed_user_ids=frozenset({10,11}),
                    mission_allowed_user_ids=frozenset({10,11}),work_ci_wait_seconds=0)
        app=self.start(cfg)
        app.config=replace(app.config,project_private_activity_enabled=True)
        peer=self.native_private_read(app,self.native_private_message(owner=11))
        self.assertIn('Нет доступных записей',peer)
        self.assertNotIn('Ожидание проверки исправления',peer)
        for msg in (self.native_private_message(chat=-123,kind='supergroup'),
                    self.native_private_message(chat=11),
                    self.native_private_message(forward_origin={'type':'user'})):
            self.api.reset_mock()
            self.assertTrue(app._handle_project_command(msg))
            self.api.call.assert_not_called()

    def test_native_private_owner_must_match_original_admission(self):
        from contextlib import closing
        app,binding,snap,ci=self.saved_child_closure()
        self.assertTrue(app.shutdown())
        cfg=replace(self.cfg,native_ci_wait=True,native_goal_assess=True,
                    native_activity_contexts=True,native_successor=True,
                    allowed_user_ids=frozenset({10,11}),work_allowed_user_ids=frozenset({10,11}),
                    mission_allowed_user_ids=frozenset({10,11}),work_ci_wait_seconds=0)
        app=self.start(cfg)
        app.config=replace(app.config,project_private_activity_enabled=True)
        # Simulate an inconsistent local receipt, not an external Telegram attack.
        # Only the routing owner changes; original admission remains intact.
        with closing(app.events._connect()) as db,db:
            db.execute('UPDATE assessment_polls SET owner_id=? WHERE event_id=?',
                       (11,binding['event_id']))
        reply=self.native_private_read(app,self.native_private_message(owner=11))
        self.assertNotIn('Ожидание проверки исправления',reply)
        self.assertNotIn('Последний записанный CI',reply)
        self.assertTrue('недоступно' in reply or 'Нет доступных записей' in reply)

    def test_native_private_changed_generation_during_read_discards_snapshot(self):
        import native_private_activity
        app,binding,snap,ci=self.saved_child_closure()
        app.config=replace(app.config,project_private_activity_enabled=True)
        read=native_private_activity._read
        def stop_after_read(*args,**kwargs):
            rows=read(*args,**kwargs)
            self.assertTrue(app.control.stop())
            return rows
        with patch.object(native_private_activity,'_read',side_effect=stop_after_read):
            reply=self.native_private_read(app)
        self.assertIn('Состояние изменилось',reply)
        self.assertNotIn('Ожидание проверки исправления',reply)

    def test_native_private_exact_alias_and_changed_repository(self):
        app,binding,snap,ci=self.saved_child_closure()
        app.config=replace(app.config,project_private_activity_enabled=True)
        for alias in ('dem','other'):
            reply=self.native_private_read(app,self.native_private_message('/activity '+alias))
            self.assertIn('Нет доступных записей',reply)
            self.assertNotIn('Ожидание проверки исправления',reply)
        app.work_repos=dict(app.work_repos,demo='owner/changed')
        reply=self.native_private_read(app)
        self.assertIn('Нет доступных записей',reply)
        self.assertNotIn('Последний записанный CI',reply)

    def test_native_private_corrupt_child_ci_fails_closed(self):
        from contextlib import closing
        import json
        app,binding,snap,ci=self.saved_child_closure()
        app.config=replace(app.config,project_private_activity_enabled=True)
        with closing(app.events._connect()) as db,db:
            db.execute('UPDATE native_successor_closures SET ci=? WHERE event_id=?',
                       (json.dumps(dict(ci,commit_sha='f'*40)),binding['event_id']))
        reply=self.native_private_read(app)
        self.assertIn('Достоверное состояние недоступно',reply)
        self.assertNotIn('Последний записанный CI',reply)

    def test_native_successor_requires_activity_context_opt_in(self):
        with self.assertRaisesRegex(ValueError,'native_successor_requires_activity_contexts'):
            self.start(replace(self.cfg,native_successor=True))

    def test_goal_assessment_requires_wait_opt_in(self):
        with self.assertRaisesRegex(ValueError,'native_goal_assess_requires_native_ci_wait'):
            self.start(replace(self.cfg,native_goal_assess=True))

    def test_two_isolated_activities_resume_their_own_chats_after_restart(self):
        import json
        import time
        from datetime import datetime, timezone, timedelta
        from contextlib import closing
        from types import SimpleNamespace
        from work_ci_reobservation import bind_event

        cfg=replace(self.cfg,native_ci_wait=True,native_goal_assess=True,
                    native_activity_contexts=True,work_ci_wait_seconds=0)
        app=self.start(cfg)
        app._start_managed_thread=lambda thread:thread.run()
        calls=[]
        bindings={}
        snapshots={}
        def stamp():
            return (datetime.now(timezone.utc)+timedelta(seconds=2)).isoformat(timespec='seconds')
        def answer(client,prompt,**kw):
            self.assertIs(client,standalone_workers(app).developer)
            cid=kw['conversation']
            assessment='assessment of existing result only' in prompt
            if assessment:
                self.assertIn(cid,('activity-chat-1','activity-chat-2'))
                work_id=int(cid[-1])
                binding=bindings[work_id]
                self.assertIn(binding['branch'],prompt)
                self.assertIn(binding['commit_sha'],prompt)
                self.assertIn('fixture goal '+str(work_id),prompt)
                self.assertIn('Do not call tools',prompt)
                self.assertIn('next_step',prompt)
                body=dict(event_id=binding['event_id'],commit_sha=binding['commit_sha'],
                          goal_state='satisfied' if work_id==1 else 'not_satisfied',
                          reason='Observed checks support the goal.' if work_id==1 else 'One acceptance criterion remains unverified.',
                          next_step=dict(decision='finish',description='',success_condition='') if work_id==1
                          else dict(decision='continue',description='Inspect the original acceptance criterion.',
                                    success_condition='Determine if the criterion is met.'))
                returned=cid
            else:
                work_id=app.work.admission_snapshot()['id']
                self.assertIsNone(cid)
                returned='activity-chat-'+str(work_id)
                self.assertIn('fixture goal '+str(work_id),prompt)
                body=dict(repository='owner/sandbox',branch=app.work.record['branch'],
                          commit_sha=('a' if work_id==1 else 'b')*40,
                          status='ready',summary='fixture changed',
                          verification=dict(route='cloud',reason='CI required'))
            calls.append((work_id,cid,returned,assessment))
            kw['on_dispatch_identity'](dict(conversation_id=cid,
                parent_message_id='parent',user_message_id='user',temporary=False))
            return SimpleNamespace(text=json.dumps(body),submitted_user_message_id='user',
                request=SimpleNamespace(conversation_id=cid,parent_message_id='parent',
                    requested_model='gpt-6-2-thinking',sent_model='gpt-6-2-thinking',
                    observed_model='gpt-6-2-thinking',requested_reasoning_effort='high',
                    sent_reasoning_effort='extended',observed_reasoning_effort='extended',
                    temporary=False,is_continuation=cid is not None,has_media=False,
                    handoff_recovery_mode=None),
                conversation=SimpleNamespace(conversation_id=returned,message_id='assistant',
                                             finish_reason='stop'))

        def pending(repo,branch,sha,**kw):
            return dict(status='pending',commit_sha=sha,run_ids=[42],
                        run_count=1,observed_at=stamp())
        with patch.object(BrowserlessHTTPClient,'send',answer), \
             patch('agent_relay.verify_remote_branch',return_value=True), \
             patch('agent_relay.observe_ci',side_effect=pending):
            for n in (1,2):
                msg={'chat':{'id':-123,'type':'supergroup'},'message_id':17+n,
                     'from':{'id':10,'is_bot':False},
                     'text':'/execute@RagnaBot start demo direct fixture goal '+str(n)}
                app._handle_explicit_action(7+n,msg,app.control.generation())
                snapshots[n]=app.work.feedback_snapshot(n)
                sha=snapshots[n]['result']['commit_sha']
                with closing(app.events._connect()) as db:
                    bindings[n]=bind_event(db,app.events.agent_id,n,'owner/sandbox',sha)
                self.assertEqual(app._assessment_waits.assessment_result(bindings[n])['phase'],'waiting')
                self.assertFalse(app._native_worker_lock.locked())
        self.assertEqual(calls,[(1,None,'activity-chat-1',False),(2,None,'activity-chat-2',False)])
        self.assertIsNone(standalone_workers(app).registry.get('developer'))
        self.assertTrue(app.shutdown())
        app=self.start(cfg)
        app._start_managed_thread=lambda thread:thread.run()
        def passed(repo,branch,sha,**kw):
            return dict(status='passed',commit_sha=sha,run_ids=[42],
                        run_count=1,observed_at=stamp())
        with patch.object(BrowserlessHTTPClient,'send',answer), \
             patch('agent_relay.observe_ci',side_effect=passed) as observe, \
             patch('agent_relay.time.time',return_value=time.time()+120):
            for _ in range(3):
                app._tick_native_ci_wait()
                app._tick_native_goal_assessment()
            self.assertEqual(observe.call_count,2)
        self.assertEqual(len(calls),4)
        self.assertCountEqual(calls[2:],[(1,'activity-chat-1','activity-chat-1',True),
                                        (2,'activity-chat-2','activity-chat-2',True)])
        for n in (1,2):
            result=app._assessment_waits.assessment_result(bindings[n])
            self.assertEqual(result['phase'],'returned')
            self.assertEqual(result['report']['goal_state'],'satisfied' if n==1 else 'not_satisfied')
            self.assertEqual(result['report']['next_step']['decision'],'finish' if n==1 else 'continue')
            self.assertFalse(result['execution_authorized'])
            self.assertEqual(app.work.feedback_snapshot(n),snapshots[n])

    def test_activity_contexts_require_goal_assessment_opt_in(self):
        with self.assertRaisesRegex(ValueError,'native_activity_contexts_requires_goal_assessment'):
            self.start(replace(self.cfg,native_activity_contexts=True))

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
