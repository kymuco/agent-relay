import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from work_ci_reobservation import bind_event, reobserve, save_receipt

BOT = 'bot-5'
REPO = 'owner/demo'
SHA = 'a' * 40
BRANCH = 'agentrelay/bot-5/' + 'b' * 32
EVENT = 'c' * 32


class ReobservationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript('CREATE TABLE identity(slot INTEGER, agent_id TEXT);'
                              'CREATE TABLE events(seq INTEGER PRIMARY KEY, event_id TEXT, body TEXT);')
        self.db.execute('INSERT INTO identity VALUES (1, ?)', (BOT,))
        self.event = dict(schema_version=1, event_id=EVENT, agent_id=BOT,
                          source='host', work_id=1, event_type='work.needs_review',
                          payload=dict(project='demo', status='needs_review', stage=1,
                                       repository=REPO, branch=BRANCH, remote_verified=True,
                                       commit_sha=SHA, ci_status='unavailable'))
        self.db.execute('INSERT INTO events VALUES (1, ?, ?)', (EVENT, json.dumps(self.event)))
        self.db.commit()

    def bind(self):
        return bind_event(self.db, BOT, 1, REPO, SHA)

    def update(self, **fields):
        self.event['payload'].update(fields)
        self.db.execute('UPDATE events SET body=?', (json.dumps(self.event),))

    def test_exact_historical_binding_and_read_only_observation(self):
        before = list(self.db.iterdump())
        binding = self.bind()
        ci = dict(status='passed', commit_sha=SHA, run_count=1, run_ids=[12],
                  observed_at='2026-12-13T06:20:13+00:00')
        with patch('work_ci_reobservation.observe_ci', return_value=ci) as observe:
            receipt = reobserve(binding)
        observe.assert_called_once()
        self.assertEqual(observe.call_args.args, (REPO, BRANCH, SHA))
        self.assertEqual(observe.call_args.kwargs['wait_seconds'], 0)
        self.assertEqual(receipt['ci'], ci)
        self.assertEqual(receipt['binding']['event_id'], EVENT)
        self.assertFalse(receipt['task_status_changed'])
        self.assertFalse(receipt['execution_authorized'])
        self.assertEqual(list(self.db.iterdump()), before)

    def test_wrong_binding_fails_closed(self):
        for args in ((BOT, True, REPO, SHA), ('bot-6', 1, REPO, SHA),
                     (BOT, 2, REPO, SHA), (BOT, 1, 'other/repo', SHA),
                     (BOT, 1, REPO, 'd'*40)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                bind_event(self.db, *args)

    def test_ineligible_history_never_reobserved(self):
        original = dict(self.event['payload'])
        for fields in (dict(remote_verified=False), dict(ci_status='failed'),
                       dict(ci_status='passed'), dict(mission_id='m'),
                       dict(branch='main'), dict(branch='agentrelay/bot-6/'+'b'*32)):
            with self.subTest(fields=fields):
                self.event['payload'] = dict(original)
                self.update(**fields)
                with self.assertRaises(ValueError): self.bind()

    def test_ambiguous_terminal_event_and_protected_history_rejected(self):
        self.db.execute('INSERT INTO events VALUES (2, ?, ?)', ('d'*32, json.dumps(self.event)))
        with self.assertRaises(ValueError): self.bind()
        self.db.execute('DELETE FROM events WHERE seq=2')
        self.db.executescript('CREATE TABLE gateway_route_fence(slot INTEGER);'
                              'INSERT INTO gateway_route_fence VALUES (1);')
        with self.assertRaises(ValueError): self.bind()

    def test_mismatched_ci_rejected_and_unknown_preserved(self):
        binding = self.bind()
        ci = dict(status='unavailable', commit_sha=SHA, run_count=0, run_ids=[],
                  observed_at='2026-12-13T06:20:13+00:00',
                  unavailable_reason='rate_limit_exhausted', retry_not_before=None)
        with patch('work_ci_reobservation.observe_ci', return_value=ci):
            self.assertEqual(reobserve(binding)['ci'], ci)
        with patch('work_ci_reobservation.observe_ci', return_value=dict(ci, commit_sha='d'*40)):
            with self.assertRaises(ValueError): reobserve(binding)

    def test_receipt_is_exclusive_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'receipt.json'
            save_receipt(path, {'value': 1})
            old = path.read_bytes()
            with self.assertRaises(OSError): save_receipt(path, {'value': 2})
            self.assertEqual(path.read_bytes(), old)
            self.assertEqual(list(Path(d).iterdir()), [path])


if __name__ == '__main__':
    unittest.main()
