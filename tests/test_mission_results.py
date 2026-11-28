"""NA-07.5.3 exact evidence, restart and durable budget tests."""
import tempfile
import unittest
from pathlib import Path
from dataclasses import replace
from unittest.mock import Mock

from agent_events import EventJournal, transition_event
from local_codex import WorkState
from mission_state import MissionStore, MissionPolicy, parse_request
from mission_admission import AdmissionFacts
from agent_relay import AgentRelay


class ResultTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.journal = EventJournal(self.root / "events.sqlite3", "bot-5")
        self.store = MissionStore(self.journal, clock=lambda: 10000)
        self.policy = MissionPolicy(frozenset({10}), {"demo": "owner/repo"}, -123, 0, True)
        m = self.store.create(parse_request("demo 60 10 3 12 | CLI | tests pass"),
            owner_user_id=10, message_id=1, policy=self.policy, arm_cognition=True,
            admission_preview=True, execution_grant=True)
        self.mid = m["mission_id"]
        self.store.claim_cognition(self.policy)
        self.store.finish_cognition(self.mid, self.policy, decision={
            "action": "propose_task", "reason": "First", "task": "Implement CLI"})
        reserved = self.store.reserve_dispatch(self.policy, AdmissionFacts(True, False, {"status": "idle"}))
        self.branch = reserved["dispatch"]["branch"]
        self.sha = "a" * 40
        self.work = WorkState(str(self.root / "work.json"), event_journal=self.journal)
        self.wid = self.work.start("demo", repository="owner/repo", branch=self.branch, mission_id=self.mid)
        self.assertTrue(self.store.bind_dispatch(self.mid, self.branch, self.wid))
        self.report = {"developer_status": "ready", "remote_verified": True,
                       "repository": "owner/repo", "branch": self.branch, "commit_sha": self.sha,
                       "developer_summary": "Worker report", "delegation": "direct"}
        stamp = "2026-01-01T00:00:00+00:00"
        wid = "bot-5-work-1-" + "b" * 32
        self.report["workspace"] = {"status": "prepared", "commit_sha": self.sha,
                                    "workspace_id": wid, "reason": "", "observed_at": stamp}
        self.report["execution"] = {"status": "passed", "commit_sha": self.sha, "workspace_id": wid,
                                    "preset": "unittest", "exit_code": 0, "tests_run": 11,
                                    "elapsed_ms": 12, "observed_at": stamp}

    def terminal(self):
        self.work.finalize(self.wid, "completed", 1, "done", result=self.report)

    def old_event(self, **changes):
        row = {"id": self.wid, "project": "demo", "repository": "owner/repo",
               "branch": self.branch, "mission_id": self.mid, "status": "completed",
               "stage": 1, "result": self.report}
        row.update(changes)
        self.journal.append([transition_event("bot-5", row)])

    def test_new_terminal_outbox_evidence_survives_missing_snapshot(self):
        self.terminal()
        self.assertEqual(self.store.collect_results(lambda _: None), 1)
        result = self.store.latest(self.policy)["work_result"]
        self.assertEqual(result["evidence_level"], "terminal_event")
        self.assertEqual(result["commit_sha"], self.sha)
        self.assertEqual(result["result"]["execution"]["tests_run"], 11)
        self.assertFalse(result["goal_evaluated"])
        self.assertEqual(self.store.collect_results(lambda _: None), 0)
        restarted = MissionStore(self.journal, clock=lambda: 10000)
        self.assertEqual(restarted.latest(self.policy)["work_result"], result)

    def test_old_result_recovery_exact_snapshot(self):
        self.old_event()
        snap = {"id": self.wid, "mission_id": self.mid, "project": "demo",
                "repository": "owner/repo", "branch": self.branch, "status": "completed",
                "result": self.report, "pending_count": 0}
        self.assertEqual(self.store.collect_results(lambda _: snap), 1)
        r = self.store.latest(self.policy)["work_result"]
        self.assertEqual(r["evidence_level"], "retained_work_snapshot")
        self.assertEqual(r["result"]["execution"]["tests_run"], 11)

    def test_old_event_without_snapshot_does_not_invent_tests(self):
        self.old_event()
        self.assertEqual(self.store.collect_results(lambda _: None), 1)
        r = self.store.latest(self.policy)["work_result"]
        self.assertEqual(r["evidence_level"], "event_only")
        self.assertTrue(r["remote_verified"])
        self.assertNotIn("result", r)

    def test_mismatched_events_ignored(self):
        self.old_event(mission_id="other")
        self.old_event(id=99)
        self.old_event(branch="other", result=None)
        self.old_event(repository="other/repo", result=None)
        self.assertEqual(self.store.collect_results(lambda _: None), 0)
        self.assertNotIn("work_result", self.store.latest(self.policy))

    def test_wrong_snapshot_does_not_attach_reports(self):
        self.old_event()
        wrong = {"id": self.wid, "mission_id": self.mid, "project": "demo",
                 "repository": "owner/repo", "branch": self.branch,
                 "status": "completed", "result": {**self.report, "commit_sha": "c"*40}}
        self.store.collect_results(lambda _: wrong)
        self.assertEqual(self.store.latest(self.policy)["work_result"]["evidence_level"], "event_only")

    def test_revoked_result_audit_does_not_reactivate(self):
        self.store.revoke(self.mid, owner_user_id=10, policy=self.policy)
        self.terminal()
        self.store.collect_results(self.work.feedback_snapshot)
        m = self.store.latest(self.policy)
        self.assertEqual(m["status"], "revoked")
        self.assertFalse(m["work_result"]["goal_evaluated"])
        self.assertIsNone(self.store.reserve_dispatch(self.policy, AdmissionFacts(True, False, {"status": "idle"})))

    def test_worker_turn_once_and_restart(self):
        self.assertEqual(self.store.latest(self.policy)["worker_turns"][0]["state"], "reserved")
        self.assertTrue(self.store.begin_worker_turn(self.mid, self.wid, self.policy))
        self.assertFalse(self.store.begin_worker_turn(self.mid, self.wid, self.policy))
        self.store.record_worker_return(self.mid)
        restarted = MissionStore(self.journal, clock=lambda: 10000)
        m = restarted.latest(self.policy)
        self.assertEqual(m["used_worker_turns"], 1)
        self.assertEqual(m["worker_turns"][0]["state"], "report_returned")
        self.assertFalse(restarted.begin_worker_turn(self.mid, self.wid, self.policy))

    def test_legacy_turn_migration_not_claimed_as_invoked(self):
        from contextlib import closing
        with closing(self.journal._connect()) as db, db:
            db.execute("DELETE FROM mission_worker_turns")
        restarted = MissionStore(self.journal, clock=lambda: 10000)
        self.assertEqual(restarted.latest(self.policy)["worker_turns"][0]["state"], "legacy_reserved")
        self.assertFalse(restarted.begin_worker_turn(self.mid, self.wid, self.policy))

    def test_expired_worker_cannot_start(self):
        expired = replace(self.policy, generation=1)
        self.assertFalse(self.store.begin_worker_turn(self.mid, self.wid, expired))

    def test_host_collect_does_not_dispatch(self):
        self.terminal()
        host = Mock()
        host.missions, host.work = self.store, self.work
        AgentRelay._collect_mission_results(host)
        self.assertIn("work_result", self.store.latest(self.policy))
        host._background.run.assert_not_called()
        host.client.send.assert_not_called()

    def test_result_cursor_bounded(self):
        self.terminal()
        self.assertEqual(self.store.collect_results(lambda _: None, limit=1), 0)
        self.assertEqual(self.store.collect_results(lambda _: None, limit=1), 1)
        self.assertEqual(self.store.collect_results(lambda _: None, limit=1), 0)
