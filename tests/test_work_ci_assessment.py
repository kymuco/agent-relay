"""Historical evidence informs verification, never grants continuation."""
import copy
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from work_ci_reobservation import assess_receipt, select_work, main
from verification_routing import admit_plan

SHA = 'a' * 40
REPO = 'owner/demo'
BOT = 'bot-5'
BRANCH = 'agentrelay/bot-5/' + 'b' * 32
EVENT = 'c' * 32
STAMP = '2026-12-13T06:38:07+00:00'


def binding():
    return dict(agent_id=BOT, work_id=1, repository=REPO, branch=BRANCH,
                commit_sha=SHA, event_id=EVENT, event_sha256='d'*64,
                prior_ci_status='unavailable')


def ci(status='passed'):
    ids = [42] if status in ('passed', 'failed', 'pending', 'incomplete') else []
    return dict(status=status, commit_sha=SHA, run_ids=ids, run_count=len(ids),
                observed_at=STAMP)


def receipt(status='passed'):
    return dict(schema='work.ci-reobservation.v1', binding=binding(), ci=ci(status),
                evidence_kind='historical_workflow_status_only',
                task_status_changed=False, current_branch_verified=False,
                semantic_certification=False, execution_authorized=False)


def work():
    return dict(id=1, status='needs_review', delegation='direct', project='demo',
                stage=1, repository=REPO, branch=BRANCH, task='Fix and verify',
                pending_amendments=[], result=dict(
                    remote_verified=True, developer_status='ready',
                    repository=REPO, branch=BRANCH, commit_sha=SHA,
                    ci=ci('unavailable'), pending_amendments=0,
                    verification=admit_plan(dict(route='cloud', reason='CI required'),
                                            SHA, {'cloud_ci': True})))


class HistoricalAssessmentTests(unittest.TestCase):
    def test_passed_ci_resolves_verification_only(self):
        old, new = work(), receipt()
        before = copy.deepcopy((old, new))
        a = assess_receipt(binding(), old, new)
        self.assertEqual(a['verification_state'], 'observed_passed')
        self.assertEqual(a['next_need'], 'goal_assessment')
        self.assertEqual(a['goal_state'], 'not_assessed')
        self.assertEqual(a['historical_status'], 'needs_review')
        self.assertEqual(a['receipt_provenance'], 'local_receipt_not_reauthenticated')
        for key in ('execution_authorized', 'task_status_changed',
                    'semantic_certification', 'current_branch_verified'):
            self.assertIs(a[key], False)
        self.assertEqual((old, new), before)

    def test_distinct_observation_outcomes(self):
        for status, state, need in (
            ('pending', 'awaiting_evidence', 'observe_later'),
            ('not_run', 'awaiting_evidence', 'observe_later'),
            ('unavailable', 'observation_unavailable', 'observation_route'),
            ('failed', 'observed_failed', 'assess_failure'),
            ('incomplete', 'verification_incomplete', 'review_verification'),
            ('not_configured', 'verification_incomplete', 'review_verification')):
            with self.subTest(status=status):
                a = assess_receipt(binding(), work(), receipt(status))
                self.assertEqual((a['verification_state'], a['next_need']), (state, need))
                self.assertFalse(a['execution_authorized'])

    def test_pending_amendments_are_not_silently_resolved(self):
        old = work()
        old['pending_amendments'] = ['new request']
        old['result']['pending_amendments'] = 1
        a = assess_receipt(binding(), old, receipt())
        self.assertEqual(a['next_need'], 'human_amendments_pending')
        self.assertEqual(a['pending_amendments'], 1)

    def test_exact_receipt_and_no_authority(self):
        for change in (
            {'binding': dict(binding(), event_sha256='e'*64)},
            {'binding': dict(binding(), work_id=True)},
            {'ci': dict(ci(), commit_sha='f'*40)},
            {'execution_authorized': True},
            {'task_status_changed': True},
            {'semantic_certification': True},
            {'current_branch_verified': True},
            {'extra': 'unexpected'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                assess_receipt(binding(), work(), dict(receipt(), **change))

    def test_work_binding_and_original_plan_required(self):
        for change in (
            {'remote_verified': False}, {'developer_status': 'blocked'},
            {'branch': 'main'}, {'commit_sha': 'f'*40},
            {'ci': ci('failed')}, {'verification': None},
            {'verification': admit_plan(dict(route='cloud', reason='CI'),
                                        SHA, {'cloud_ci': False})},
            {'verification': admit_plan(dict(route='hybrid', reason='CI + local', preset='unittest'),
                                        SHA, {'cloud_ci': True, 'local_presets': ['unittest']})}):
            old = work()
            old['result'].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                assess_receipt(binding(), old, receipt())
        for change in ({'mission_id': 'm'}, {'status': 'completed'},
                       {'delegation': 'coordinated'}, {'id': True}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                assess_receipt(binding(), dict(work(), **change), receipt())

    def test_older_receipt_is_rejected(self):
        saved = receipt()
        saved['ci']['observed_at'] = '2026-12-13T06:38:06+00:00'
        with self.assertRaises(ValueError):
            assess_receipt(binding(), work(), saved)

    def test_exact_selection_from_current_or_history(self):
        old = work()
        self.assertEqual(select_work(dict(old, history=[]), 1)['id'], 1)
        self.assertEqual(select_work({'id': 2, 'history': [old]}, 1), old)
        for data in ({'id': 2, 'history': []}, {'id': 2, 'history': [old, old]},
                     dict(old, history=[old]), {'id': 2, 'history': [dict(old, id=True)]}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                select_work(data, 1)

    def test_saved_receipt_cli_never_observes_or_writes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            profile = root / 'native-test'
            profile.mkdir()
            with closing(sqlite3.connect(root/'ownership.sqlite3')) as db, db:
                db.execute('CREATE TABLE profiles(profile TEXT, bot_id INTEGER)')
                db.execute('INSERT INTO profiles VALUES (?, ?)', ('native-test', 5))
            event = dict(schema_version=1, source='host', agent_id=BOT, work_id=1,
                         event_id=EVENT, event_type='work.needs_review',
                         payload=dict(status='needs_review', project='demo', stage=1,
                                      remote_verified=True, repository=REPO, branch=BRANCH,
                                      commit_sha=SHA, ci_status='unavailable'))
            raw = json.dumps(event)
            import hashlib
            with closing(sqlite3.connect(profile/'work.json.events.sqlite3')) as db, db:
                db.executescript('CREATE TABLE identity(slot INTEGER, agent_id TEXT);'
                                 'CREATE TABLE events(seq INTEGER PRIMARY KEY, event_id TEXT, body TEXT);')
                db.execute('INSERT INTO identity VALUES (1, ?)', (BOT,))
                db.execute('INSERT INTO events VALUES (1, ?, ?)', (EVENT, raw))
            (profile/'work.json').write_text(json.dumps(work()), encoding='utf-8')
            path = root/'receipt.json'
            saved = receipt()
            saved['binding']['event_sha256'] = hashlib.sha256(raw.encode()).hexdigest()
            path.write_text(json.dumps(saved), encoding='utf-8')
            before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
            args = ['tool', '--profile', 'native-test', '--work-id', '1',
                    '--repository', REPO, '--commit', SHA, '--receipt', str(path)]
            out = io.StringIO()
            with patch('agent_profile.profile_directory', return_value=profile), \
                 patch('sys.argv', args), \
                 patch('work_ci_reobservation.observe_ci') as observe, \
                 redirect_stdout(out):
                self.assertEqual(main(), 0)
                observe.assert_not_called()
            self.assertEqual(json.loads(out.getvalue())['verification_state'], 'observed_passed')
            self.assertEqual({p: p.read_bytes() for p in root.rglob('*') if p.is_file()}, before)


if __name__ == '__main__':
    unittest.main()
