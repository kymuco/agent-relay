import copy
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from agent_events import EventJournal, transition_event
from work_ci_reobservation import bind_event

BOT = 'bot-5'
REPO = 'owner/demo'
BRANCH = 'agentrelay/bot-5/' + 'b' * 32
SHA = 'a' * 40
GEN = 7


def observation(status='passed', sha=SHA, stamp='2026-12-13T06:38:07+00:00'):
    ids = [42] if status in ('passed', 'failed', 'pending', 'incomplete') else []
    return dict(status=status, commit_sha=sha, run_ids=ids,
                run_count=len(ids), observed_at=stamp)


class AssessmentWaitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'events.sqlite3'
        self.journal = EventJournal(self.path, BOT)
        self.original = dict(id=1, project='demo', status='needs_review', stage=1,
            repository=REPO, branch=BRANCH, result=dict(repository=REPO, branch=BRANCH,
                commit_sha=SHA, remote_verified=True, ci=observation('unavailable')))
        event = transition_event(BOT, self.original)
        event['occurred_at'] = '2026-12-13T06:20:21+00:00'
        self.journal.append([event])
        with closing(sqlite3.connect(self.path)) as db:
            self.binding = bind_event(db, BOT, 1, REPO, SHA)

    def waits(self):
        # The explicit assertion makes the missing baseline feature a RED failure.
        import agent_events
        self.assertTrue(hasattr(agent_events, 'AssessmentWaits'), 'durable wait API missing')
        return agent_events.AssessmentWaits(EventJournal(self.path, BOT))

    def test_restart_wait_match_claim_once_without_rewriting_history(self):
        old = self.journal.read()
        w = self.waits()
        self.assertTrue(w.arm(self.binding, GEN))
        self.assertIsNone(w.claim(self.binding, GEN))
        w = self.waits()
        self.assertEqual(w.read(self.binding)['phase'], 'waiting')
        self.assertTrue(w.offer(self.binding, observation(), GEN))
        w = self.waits()
        self.assertEqual(w.read(self.binding)['phase'], 'ready')
        claimed = w.claim(self.binding, GEN)
        self.assertEqual(claimed['ci'], observation())
        self.assertEqual(claimed['binding'], self.binding)
        self.assertFalse(claimed['execution_authorized'])
        self.assertFalse(claimed['task_status_changed'])
        self.assertEqual(claimed['goal_state'], 'not_assessed')
        w = self.waits()
        self.assertEqual(w.read(self.binding)['phase'], 'claimed')
        self.assertIsNone(w.claim(self.binding, GEN))
        self.assertFalse(w.offer(self.binding, observation(), GEN))
        self.assertEqual(self.journal.read(), old)

    def test_unrelated_and_nonterminal_observations_do_not_wake(self):
        w = self.waits()
        w.arm(self.binding, GEN)
        for ci in (observation('pending'), observation('unavailable'), observation('not_run'),
                   observation('passed', sha='f'*40),
                   observation(stamp='2026-12-13T06:20:20+00:00'),
                   dict(observation(), run_ids=[True])):
            with self.subTest(ci=ci):
                self.assertFalse(w.offer(self.binding, ci, GEN))
        for key, value in (('repository','other/demo'), ('branch','main'), ('event_sha256','f'*64)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                w.offer(dict(self.binding, **{key:value}), observation(), GEN)
        self.assertEqual(w.read(self.binding)['phase'], 'waiting')

    def test_duplicate_arm_and_offer_do_not_replace_observation(self):
        w = self.waits()
        self.assertTrue(w.arm(self.binding, GEN))
        self.assertFalse(w.arm(self.binding, GEN))
        self.assertTrue(w.offer(self.binding, observation('failed'), GEN))
        self.assertFalse(w.offer(self.binding, observation('passed'), GEN))
        self.assertEqual(w.claim(self.binding, GEN)['ci']['status'], 'failed')
        self.assertFalse(w.arm(self.binding, GEN))
        with self.assertRaises(ValueError):
            w.arm(self.binding, GEN+1)

    def test_generation_change_and_revocation_fail_closed(self):
        w = self.waits()
        w.arm(self.binding, GEN)
        self.assertFalse(w.offer(self.binding, observation(), GEN+1))
        self.assertTrue(w.offer(self.binding, observation(), GEN))
        self.assertIsNone(w.claim(self.binding, GEN+1))
        self.assertTrue(w.revoke(self.binding, GEN+1))
        w = self.waits()
        self.assertEqual(w.read(self.binding)['phase'], 'revoked')
        self.assertIsNone(w.claim(self.binding, GEN))
        self.assertFalse(w.offer(self.binding, observation(), GEN))
        self.assertFalse(w.arm(self.binding, GEN))

    def test_two_claimers_cannot_both_receive_one_observation(self):
        w = self.waits()
        w.arm(self.binding, GEN)
        w.offer(self.binding, observation(), GEN)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: w.claim(self.binding, GEN), range(2)))
        self.assertEqual(sum(x is not None for x in results), 1)

    def test_protected_history_and_invalid_generation_are_rejected(self):
        w = self.waits()
        for bad in (True, -1, 2**63, '7'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                w.arm(self.binding, bad)
        w.arm(self.binding, GEN)
        w.offer(self.binding, observation(), GEN)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript('CREATE TABLE gateway_route_fence(slot INTEGER);'
                             'INSERT INTO gateway_route_fence VALUES (1);')
        with self.assertRaises(ValueError):
            w.claim(self.binding, GEN)

    def test_unarmed_observation_does_not_create_wait(self):
        w = self.waits()
        self.assertFalse(w.offer(self.binding, observation(), GEN))
        self.assertIsNone(w.read(self.binding))
        self.assertIsNone(w.claim(self.binding, GEN))
        self.assertFalse(w.revoke(self.binding, GEN))

    def poll(self, at=1000):
        return dict(project='demo', owner_id=10, chat_id=-123, next_at=at)

    def test_poll_reservation_persists_and_latches_terminal_evidence(self):
        w = self.waits()
        self.assertTrue(w.arm(self.binding, GEN, poll=self.poll()))
        self.assertIsNone(w.reserve_poll(GEN, 999, lambda _: True))
        claim = w.reserve_poll(GEN, 1000, lambda _: True)
        self.assertEqual(claim['attempt'], 1)
        self.assertEqual(claim['owner_id'], 10)
        self.assertEqual(claim['binding'], self.binding)
        w = self.waits()
        self.assertIsNone(w.reserve_poll(GEN, 1059, lambda _: True))
        self.assertTrue(w.finish_poll(claim, observation(), 1001))
        self.assertFalse(w.finish_poll(claim, observation('failed'), 1002))
        self.assertIsNone(w.reserve_poll(GEN, 2000, lambda _: True))
        self.assertEqual(w.read(self.binding)['phase'], 'ready')
        self.assertEqual(w.read(self.binding)['ci'], observation())

    def test_poll_rate_limit_defers_and_stale_claim_cannot_settle(self):
        w = self.waits()
        w.arm(self.binding, GEN, poll=self.poll())
        claim = w.reserve_poll(GEN, 1000, lambda _: True)
        limited = dict(observation('unavailable'),
                       unavailable_reason='rate_limit_exhausted', retry_not_before=5000)
        self.assertTrue(w.finish_poll(claim, limited, 1001))
        self.assertIsNone(w.reserve_poll(GEN, 4999, lambda _: True))
        next_claim = w.reserve_poll(GEN, 5000, lambda _: True)
        self.assertEqual(next_claim['attempt'], 2)
        self.assertFalse(w.finish_poll(claim, observation(), 5001))
        self.assertTrue(w.finish_poll(next_claim, observation(), 5001))

    def test_poll_budget_and_restart_never_repeat_consumed_attempt(self):
        w = self.waits()
        w.arm(self.binding, GEN, poll=self.poll())
        for n in range(8):
            w = self.waits()
            claim = w.reserve_poll(GEN, 1000+60*n, lambda _: True)
            self.assertEqual(claim['attempt'], n+1)
        self.assertIsNone(w.reserve_poll(GEN, 99999, lambda _: True))
        self.assertEqual(w.read(self.binding)['phase'], 'waiting')

    def test_poll_generation_and_owner_scope(self):
        w = self.waits()
        w.arm(self.binding, GEN, poll=self.poll())
        self.assertIsNone(w.reserve_poll(GEN+1, 1000, lambda _: True))
        self.assertIsNone(w.reserve_poll(GEN, 1000, lambda _: False))
        self.assertIsNone(w.reserve_poll(GEN, 2000, lambda _: True))
        self.assertEqual(w.read(self.binding)['phase'], 'revoked')


    def context(self):
        from action_policy import request_digest
        request = '/execute@RagnaBot start demo direct fix and verify'
        return dict(conversation_id='developer-chat', request=request,
                    request_sha256=request_digest(request), snapshot_sha256='e'*64,
                    proposal_id='f'*64, message_id=17, update_id=7,
                    github_login='kymuco')

    def ready_context(self):
        w = self.waits()
        w.arm(self.binding, GEN, poll=self.poll(), context=self.context())
        claim = w.reserve_poll(GEN, 1000, lambda _: True)
        self.assertTrue(w.finish_poll(claim, observation(), 1001))
        return w

    def test_context_bound_assessment_is_once_only_across_reopen(self):
        w = self.ready_context()
        self.assertIsNone(w.claim(self.binding, GEN))
        self.assertIsNone(w.reserve_assessment(GEN+1, lambda _: True))
        self.assertIsNone(w.reserve_assessment(GEN, lambda _: False))
        w = self.waits()
        claim = w.reserve_assessment(GEN, lambda item: item['context']==self.context())
        self.assertEqual(claim['context'],self.context())
        self.assertEqual(claim['ci'],observation())
        self.assertFalse(claim['execution_authorized'])
        w = self.waits()
        self.assertIsNone(w.reserve_assessment(GEN, lambda _: True))
        self.assertEqual(w.assessment_result(self.binding)['phase'],'unknown')
        report = dict(event_id=self.binding['event_id'],commit_sha=SHA,
                      goal_state='satisfied',reason='Observed checks support the goal.',
                      provenance='developer_reported_only')
        self.assertTrue(w.finish_assessment(claim,report))
        self.assertFalse(w.finish_assessment(claim,report))
        self.assertEqual(w.assessment_result(self.binding)['report'],report)
        self.assertFalse(w.assessment_result(self.binding)['semantic_certification'])

    def test_automatic_context_accepts_only_reserved_poll_evidence(self):
        w = self.waits()
        self.assertTrue(w.arm(self.binding,GEN,poll=self.poll(),context=self.context()))
        self.assertFalse(w.offer(self.binding,observation(),GEN))
        self.assertIsNone(w.reserve_assessment(GEN,lambda _:True))

    def test_context_digest_and_report_scope_rejected(self):
        w = self.waits()
        with self.assertRaises(ValueError):
            w.arm(self.binding,GEN,poll=self.poll(),
                  context=dict(self.context(),request_sha256='0'*64))
        w = self.ready_context()
        claim = w.reserve_assessment(GEN,lambda _:True)
        report = dict(event_id=self.binding['event_id'],commit_sha='0'*40,
                      goal_state='satisfied',reason='wrong SHA',provenance='developer_reported_only')
        self.assertFalse(w.finish_assessment(claim,report))
        self.assertEqual(w.assessment_result(self.binding)['phase'],'unknown')


    def test_isolated_wait_capacity_and_release(self):
        w=self.waits()
        self.assertTrue(w.arm(self.binding,GEN,poll=self.poll(),max_pending=4))
        bindings=[self.binding]
        for n in range(2,6):
            work=copy.deepcopy(self.original)
            work.update(id=n,branch='agentrelay/bot-5/'+format(n,'032x'))
            work['result']['branch']=work['branch']
            event=transition_event(BOT,work)
            event['occurred_at']='2026-12-13T06:20:21+00:00'
            self.journal.append([event])
            with closing(sqlite3.connect(self.path)) as db:
                bindings.append(bind_event(db,BOT,n,REPO,SHA))
        for binding in bindings[1:4]:
            self.assertTrue(w.arm(binding,GEN,poll=self.poll(),max_pending=4))
        self.assertFalse(w.arm(bindings[4],GEN,poll=self.poll(),max_pending=4))
        self.assertIsNone(w.read(bindings[4]))
        self.assertTrue(w.offer(bindings[0],observation(),GEN))
        self.assertTrue(w.arm(bindings[4],GEN,poll=self.poll(),max_pending=4))
        with self.assertRaises(ValueError):
            w.arm(bindings[4],GEN,poll=self.poll(),max_pending=100)


    def test_semantic_successor_local_cli_reads_without_network_or_journal_write(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from work_ci_reobservation import main
        w=self.ready_context()
        claim=w.reserve_assessment(GEN,lambda _:True)
        report=dict(event_id=self.binding['event_id'],commit_sha=SHA,
                    goal_state='not_satisfied',reason='Boundary criterion remains unmet.',
                    provenance='developer_reported_only',
                    next_step=dict(decision='continue',description='Inspect boundary case.',
                                   success_condition='Determine cause of failure.'))
        self.assertTrue(w.finish_assessment(claim,report))
        root=Path(self.tmp.name).resolve()
        profile=root/'native-test'
        profile.mkdir()
        # Copy a consistent SQLite snapshot; do not copy a live WAL file.
        with closing(sqlite3.connect(self.path)) as src, \
             closing(sqlite3.connect(profile/'work.json.events.sqlite3')) as dst:
            src.backup(dst)
        with closing(sqlite3.connect(root/'ownership.sqlite3')) as db,db:
            db.execute('CREATE TABLE profiles(profile TEXT, bot_id INTEGER)')
            db.execute('INSERT INTO profiles VALUES (?,?)',('native-test',5))
        journal=profile/'work.json.events.sqlite3'
        before=journal.read_bytes()
        args=['tool','--profile','native-test','--work-id','1','--repository',REPO,
              '--commit',SHA,'--goal-result']
        out=io.StringIO()
        with patch('agent_profile.profile_directory',return_value=profile), \
             patch('sys.argv',args),patch('work_ci_reobservation.observe_ci') as observe, \
             redirect_stdout(out):
            self.assertEqual(main(),0)
            observe.assert_not_called()
        value=json.loads(out.getvalue())
        self.assertEqual(value['phase'],'returned')
        self.assertEqual(value['report'],report)
        self.assertFalse(value['execution_authorized'])
        self.assertFalse(value['task_status_changed'])
        self.assertNotIn('conversation_id',value)
        self.assertEqual(journal.read_bytes(),before)


    def successor_ready(self, *, grant=True, status='failed', state='not_satisfied'):
        from action_policy import request_digest
        context=self.context()
        request='/execute@RagnaBot start demo direct [repair-once] fix and verify'
        context.update(request=request,request_sha256=request_digest(request))
        if grant:
            context['repair_once']=True
        w=self.waits()
        w.arm(self.binding,GEN,poll=self.poll(),context=context)
        poll=w.reserve_poll(GEN,1000,lambda _:True)
        self.assertTrue(w.finish_poll(poll,observation(status),1001))
        claim=w.reserve_assessment(GEN,lambda _:True)
        report=dict(event_id=self.binding['event_id'],commit_sha=SHA,goal_state=state,
                    reason='A criterion remains unmet.' if state!='satisfied' else 'Goal met.',
                    provenance='developer_reported_only',
                    next_step=dict(decision='continue',description='Fix boundary case.',
                                   success_condition='Original tests pass.') if state!='satisfied'
                    else dict(decision='finish',description='',success_condition=''))
        self.assertTrue(w.finish_assessment(claim,report))
        return w

    def test_successor_requires_original_grant_and_failed_host_ci(self):
        for grant,status,state in ((False,'failed','not_satisfied'),
                                   (True,'passed','not_satisfied'),
                                   (True,'failed','satisfied')):
            with self.subTest(grant=grant,status=status,state=state):
                w=self.successor_ready(grant=grant,status=status,state=state)
                self.assertIsNone(w.reserve_successor(GEN,lambda _:True))
                with closing(sqlite3.connect(self.path)) as db,db:
                    for table in ('assessment_contexts','assessment_polls','assessment_waits'):
                        db.execute('DELETE FROM '+table)

    def test_successor_durable_reservation_never_replayed(self):
        w=self.successor_ready()
        self.assertIsNone(w.reserve_successor(GEN+1,lambda _:True))
        self.assertIsNone(w.reserve_successor(GEN,lambda _:False))
        claim=w.reserve_successor(GEN,lambda _:True)
        self.assertEqual(claim['proposal']['next_step']['decision'],'continue')
        self.assertEqual(claim['binding'],self.binding)
        w=self.waits()
        self.assertIsNone(w.reserve_successor(GEN,lambda _:True))
        self.assertEqual(w.assessment_result(self.binding)['successor']['phase'],'unknown')
        result=dict(status='verified_commit',commit_sha='d'*40,ci=observation(sha='d'*40))
        self.assertFalse(w.finish_successor(claim,dict(result,commit_sha=SHA)))
        self.assertTrue(w.finish_successor(claim,result))
        self.assertFalse(w.finish_successor(claim,result))
        projected=w.assessment_result(self.binding)
        self.assertEqual(projected['successor']['result'],result)
        self.assertFalse(projected['execution_authorized'])
        self.assertFalse(projected['task_status_changed'])
        self.assertIsNone(w.reserve_successor(GEN,lambda _:True))


    def closure_ready(self, status='pending'):
        w=self.successor_ready()
        claim=w.reserve_successor(GEN,lambda _:True)
        result=dict(status='verified_commit',commit_sha='d'*40,
                    ci=observation(status,sha='d'*40,stamp='2026-12-13T06:39:00+00:00'))
        self.assertTrue(w.finish_successor(claim,result))
        self.assertTrue(hasattr(w,'reserve_successor_poll'),
                        'NCD-03e.3: durable successor observation API missing')
        return w, result

    def test_successor_child_wait_survives_restart_without_rewriting_root(self):
        w,result=self.closure_ready()
        root=w.assessment_result(self.binding)
        history=self.journal.read()
        w=self.waits()
        self.assertIsNone(w.reserve_successor_poll(GEN+1,1000,lambda _:True))
        poll=w.reserve_successor_poll(GEN,1000,lambda _:True)
        self.assertEqual(poll['binding'],self.binding)
        self.assertEqual(poll['commit_sha'],result['commit_sha'])
        self.assertFalse(w.finish_successor_poll(poll,observation('passed',sha=SHA),1001))
        self.assertFalse(w.finish_successor_poll(poll,observation('passed',sha='d'*40,
            stamp='2026-12-13T06:38:06+00:00'),1001))
        ci=observation('passed',sha='d'*40,stamp='2026-12-13T06:40:00+00:00')
        self.assertTrue(w.finish_successor_poll(poll,ci,1001))
        self.assertFalse(w.finish_successor_poll(poll,ci,1002))
        w=self.waits()
        projected=w.assessment_result(self.binding)
        self.assertEqual(projected['report'],root['report'])
        self.assertEqual(projected['successor']['result'],result)
        self.assertEqual(projected['successor']['closure']['ci'],ci)
        self.assertEqual(projected['successor']['closure']['phase'],'ready')
        self.assertEqual(self.journal.read(),history)
        self.assertIsNone(w.reserve_successor_poll(GEN,2000,lambda _:True))
        self.assertIsNone(w.reserve_successor(GEN,lambda _:True))

    def test_successor_initial_terminal_evidence_does_not_require_extra_poll(self):
        w,result=self.closure_ready('failed')
        self.assertIsNone(w.reserve_successor_poll(GEN,1000,lambda _:True))
        closure=w.assessment_result(self.binding)['successor']['closure']
        self.assertEqual(closure['phase'],'ready')
        self.assertEqual(closure['ci'],result['ci'])
        self.assertFalse(w.assessment_result(self.binding)['execution_authorized'])

    def test_successor_closure_assessment_is_once_only_and_child_bound(self):
        w,result=self.closure_ready('passed')
        self.assertTrue(hasattr(w,'reserve_successor_assessment'),
                        'NCD-03e.3: durable successor assessment API missing')
        self.assertIsNone(w.reserve_successor_assessment(GEN+1,lambda _:True))
        self.assertIsNone(w.reserve_successor_assessment(GEN,lambda _:False))
        claim=w.reserve_successor_assessment(GEN,lambda _:True)
        self.assertEqual(claim['binding'],self.binding)
        self.assertEqual(claim['commit_sha'],result['commit_sha'])
        self.assertEqual(claim['ci'],result['ci'])
        w=self.waits()
        self.assertIsNone(w.reserve_successor_assessment(GEN,lambda _:True))
        self.assertEqual(w.assessment_result(self.binding)['successor']['closure']['phase'],'unknown')
        report=dict(event_id=self.binding['event_id'],commit_sha='d'*40,
            goal_state='satisfied',reason='Original goal supported by the evidence.',
            provenance='developer_reported_only',
            next_step=dict(decision='finish',description='',success_condition=''))
        self.assertFalse(w.finish_successor_assessment(claim,dict(report,commit_sha=SHA)))
        self.assertTrue(w.finish_successor_assessment(claim,report))
        self.assertFalse(w.finish_successor_assessment(claim,report))
        projected=w.assessment_result(self.binding)
        self.assertEqual(projected['successor']['closure']['report'],report)
        self.assertEqual(projected['successor']['closure']['phase'],'returned')
        self.assertFalse(projected['execution_authorized'])
        self.assertFalse(projected['semantic_certification'])
        self.assertFalse(projected['task_status_changed'])
        self.assertIsNone(w.reserve_successor(GEN,lambda _:True))

    def test_successor_unknown_effect_never_opens_child_wait(self):
        w=self.successor_ready()
        claim=w.reserve_successor(GEN,lambda _:True)
        self.assertTrue(hasattr(w,'reserve_successor_poll'),
                        'NCD-03e.3: durable successor observation API missing')
        self.assertIsNone(w.reserve_successor_poll(GEN,1000,lambda _:True))
        self.assertTrue(w.finish_successor(claim,dict(status='unverified',
                                                     commit_sha='d'*40,ci=None)))
        self.assertIsNone(w.reserve_successor_poll(GEN,2000,lambda _:True))
        self.assertIsNone(w.reserve_successor_assessment(GEN,lambda _:True))
        self.assertIsNone(w.reserve_successor(GEN,lambda _:True))


    def other_wait_bindings(self, count):
        bindings=[]
        for n in range(2,2+count):
            work=copy.deepcopy(self.original)
            work.update(id=n,branch='agentrelay/bot-5/'+format(n,'032x'))
            work['result']['branch']=work['branch']
            event=transition_event(BOT,work)
            event['occurred_at']='2026-12-13T06:20:21+00:00'
            self.journal.append([event])
            with closing(sqlite3.connect(self.path)) as db:
                bindings.append(bind_event(db,BOT,n,REPO,SHA))
        return bindings

    def test_child_and_root_waits_share_capacity_and_release(self):
        w,result=self.closure_ready()
        bindings=self.other_wait_bindings(4)
        for binding in bindings[:3]:
            self.assertTrue(w.arm(binding,GEN,poll=self.poll(),max_pending=4))
        self.assertFalse(w.arm(bindings[3],GEN,poll=self.poll(),max_pending=4))
        self.assertIsNone(w.read(bindings[3]))
        poll=w.reserve_successor_poll(GEN,1000,lambda _:True)
        self.assertTrue(w.finish_successor_poll(poll,observation('passed',
            sha=result['commit_sha'],stamp='2026-12-13T06:40:00+00:00'),1001))
        self.assertTrue(w.arm(bindings[3],GEN,poll=self.poll(),max_pending=4))

    def test_repair_not_reserved_while_all_four_observation_slots_occupied(self):
        w=self.successor_ready()
        bindings=self.other_wait_bindings(4)
        for binding in bindings:
            self.assertTrue(w.arm(binding,GEN,poll=self.poll(),max_pending=4))
        self.assertIsNone(w.reserve_successor(GEN,lambda _:True))
        self.assertNotIn('successor',w.assessment_result(self.binding))
        self.assertTrue(w.offer(bindings[0],observation(),GEN))
        self.assertIsNotNone(w.reserve_successor(GEN,lambda _:True))

    def test_child_poll_rate_limit_and_stale_reservation(self):
        w,result=self.closure_ready()
        sha=result['commit_sha']
        first=w.reserve_successor_poll(GEN,1000,lambda _:True)
        limited=dict(observation('unavailable',sha=sha,
            stamp='2026-12-13T06:40:00+00:00'),
            unavailable_reason='rate_limit_exhausted',retry_not_before=5000)
        self.assertTrue(w.finish_successor_poll(first,limited,1001))
        w=self.waits()
        self.assertIsNone(w.reserve_successor_poll(GEN,4999,lambda _:True))
        second=w.reserve_successor_poll(GEN,5000,lambda _:True)
        self.assertEqual(second['attempt'],2)
        terminal=observation('passed',sha=sha,stamp='2026-12-13T06:41:00+00:00')
        self.assertFalse(w.finish_successor_poll(first,terminal,5001))
        self.assertFalse(w.finish_successor_poll(second,observation('passed',
            sha=sha,stamp='2026-12-13T06:39:30+00:00'),5001))
        self.assertTrue(w.finish_successor_poll(second,terminal,5001))
        self.assertEqual(w.assessment_result(self.binding)['successor']['closure']['ci'],terminal)

    def test_child_poll_budget_survives_restarts_without_repeating_attempt(self):
        w,result=self.closure_ready()
        for n in range(8):
            w=self.waits()
            poll=w.reserve_successor_poll(GEN,1000+60*n,lambda _:True)
            self.assertIsNotNone(poll)
            self.assertEqual(poll['attempt'],n+1)
        self.assertIsNone(w.reserve_successor_poll(GEN,99999,lambda _:True))
        self.assertIsNone(w.reserve_successor_assessment(GEN,lambda _:True))
        closure=w.assessment_result(self.binding)['successor']['closure']
        self.assertEqual(closure['attempts'],8)
        self.assertEqual(closure['phase'],'exhausted')

    def test_child_not_configured_does_not_poll_or_assess(self):
        w,result=self.closure_ready('not_configured')
        self.assertIsNone(w.reserve_successor_poll(GEN,1000,lambda _:True))
        self.assertIsNone(w.reserve_successor_assessment(GEN,lambda _:True))
        closure=w.assessment_result(self.binding)['successor']['closure']
        self.assertEqual(closure['phase'],'exhausted')
        self.assertEqual(closure['ci'],result['ci'])



if __name__ == '__main__':
    unittest.main()
