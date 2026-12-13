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


if __name__ == '__main__':
    unittest.main()
