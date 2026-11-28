"""NA-07.5.1 offline policy and durable preview tests."""
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from agent_events import EventJournal
from mission_state import MissionStore, MissionPolicy, MissionRejected, parse_request
from mission_admission import AdmissionFacts, evaluate_admission
from agent_control import ControlState
from agent_relay import AgentRelay


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.journal = EventJournal(self.root / "events.sqlite3", "bot-5")
        self.now = 10000
        self.store = MissionStore(self.journal, clock=lambda: self.now)
        self.policy = MissionPolicy(frozenset({10}), {"demo": "owner/repo"}, -123, 0)
        self.request = parse_request("demo 60 10 3 12 | CLI | tests pass")
        self.decision = {"action": "propose_task", "reason": "First", "task": "Implement CLI"}
        self.facts = AdmissionFacts(True, False, {"id": 0, "status": "idle"})

    def prepare(self, *, preview=True, decision=None):
        mission = self.store.create(self.request, owner_user_id=10, message_id=1,
                                    policy=self.policy, arm_cognition=True,
                                    admission_preview=preview)
        self.store.claim_cognition(self.policy)
        self.store.finish_cognition(mission["mission_id"], self.policy,
                                    decision=self.decision if decision is None else decision)
        return self.store.latest(self.policy)

    def test_preview_is_durable_non_executable_and_once(self):
        mission = self.prepare()
        result = self.store.preview_admission(self.policy, self.facts)
        self.assertEqual(result["outcome"], "eligible_preview")
        self.assertEqual(result["repository"], "owner/repo")
        self.assertEqual(result["capability"], "github.develop")
        self.assertFalse(result["execution_enabled"])
        self.assertEqual(result["mission_id"], mission["mission_id"])
        self.assertEqual(len(result["proposal_sha256"]), 64)
        restarted = MissionStore(self.journal, clock=lambda: self.now)
        self.assertEqual(restarted.latest(self.policy)["admission"], result)
        self.assertIsNone(restarted.preview_admission(self.policy, self.facts))
        self.assertEqual(restarted.latest(self.policy)["used_tasks"], 0)
        self.assertEqual(restarted.latest(self.policy)["used_worker_turns"], 0)

    def test_normal_mission_never_promoted(self):
        self.prepare(preview=False)
        self.assertIsNone(self.store.preview_admission(self.policy, self.facts))
        self.assertNotIn("admission", self.store.latest(self.policy))

    def test_preview_requires_cognition(self):
        with self.assertRaises(MissionRejected):
            self.store.create(self.request, owner_user_id=10, message_id=1,
                              policy=self.policy, admission_preview=True)

    def test_busy_defers_without_consuming(self):
        self.prepare()
        self.assertIsNone(self.store.preview_admission(self.policy, replace(self.facts, worker_busy=True)))
        self.assertIsNone(self.store.preview_admission(self.policy, replace(self.facts, work={"status": "running"})))
        self.assertEqual(self.store.preview_admission(self.policy, self.facts)["outcome"], "eligible_preview")

    def test_unavailable_and_non_task_decisions(self):
        mission = self.prepare()
        self.assertEqual(evaluate_admission(mission, self.decision, replace(self.facts, runtime_ready=False))["outcome"], "deny")
        self.assertEqual(evaluate_admission(mission, {"action": "wait", "reason": "Wait", "task": ""}, self.facts)["outcome"], "ignore")
        self.assertEqual(evaluate_admission(mission, {**self.decision, "repository": "other/repo"}, self.facts)["outcome"], "deny")

    def test_budget_and_scope(self):
        mission = self.prepare()
        for change in ({"used_tasks": 3}, {"used_worker_turns": 12}, {"used_decisions": 11}, {"merge_allowed": True}):
            self.assertEqual(evaluate_admission({**mission, **change}, self.decision, self.facts)["outcome"], "deny")

    def test_generation_change_blocks_preview(self):
        self.prepare()
        self.assertIsNone(self.store.preview_admission(replace(self.policy, generation=1), self.facts))
        self.assertEqual(self.store.latest(self.policy)["status"], "invalidated")

    def test_expiry_blocks_preview(self):
        mission = self.prepare()
        self.now = mission["expires_at"]
        self.assertIsNone(self.store.preview_admission(self.policy, self.facts))

    def test_revocation_blocks_preview(self):
        mission = self.prepare()
        self.store.revoke(mission["mission_id"], owner_user_id=10, policy=self.policy)
        self.assertIsNone(self.store.preview_admission(self.policy, self.facts))

    def test_host_preview_never_calls_executor(self):
        self.prepare()
        host = Mock()
        host.missions = self.store
        host.control = ControlState(str(self.root / "control.json"))
        host._shutdown.is_set.return_value = False
        host._mission_policy.return_value = self.policy
        host.config.action_mode = "execute"
        host.config.work_executor = "github"
        host._native_worker_lock.locked.return_value = False
        host.work.admission_snapshot.return_value = self.facts.work
        AgentRelay._tick_mission_admission(host)
        self.assertEqual(self.store.latest(self.policy)["admission"]["outcome"], "eligible_preview")
        host.work.start.assert_not_called()
        host._background.run.assert_not_called()
        host.client.send.assert_not_called()
        host.api.call.assert_not_called()
        host.action_claims.claim.assert_not_called()

    def test_host_paused_no_preview(self):
        self.prepare()
        host = Mock()
        host.missions = self.store
        host.control = ControlState(str(self.root / "control.json"))
        host.control.stop()
        host._shutdown.is_set.return_value = False
        AgentRelay._tick_mission_admission(host)
        self.assertNotIn("admission", self.store.latest(self.policy))
