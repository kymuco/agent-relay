"""NA-07.5.2 offline durable one-shot dispatch and scope checks."""
import tempfile
from contextlib import closing
import unittest
from pathlib import Path
from dataclasses import replace
from unittest.mock import Mock
from agent_events import EventJournal
from agent_control import ControlState
from mission_state import MissionStore, MissionPolicy, parse_request
from mission_admission import AdmissionFacts
from local_codex import WorkState
from agent_relay import AgentRelay


class DispatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.journal = EventJournal(self.root / "events.sqlite3", "bot-5")
        self.store = MissionStore(self.journal, clock=lambda: 10000)
        self.policy = MissionPolicy(frozenset({10}), {"demo": "owner/repo"}, -123, 0, True)
        self.request = parse_request("demo 60 10 3 12 | CLI | tests pass")
        self.facts = AdmissionFacts(True, False, {"id": 0, "status": "idle"})

    def prepare(self, execute=True):
        m = self.store.create(self.request, owner_user_id=10, message_id=1,
                              policy=self.policy, arm_cognition=True, admission_preview=True,
                              execution_grant=execute)
        self.store.claim_cognition(self.policy)
        self.store.finish_cognition(m["mission_id"], self.policy, decision={
            "action": "propose_task", "reason": "First", "task": "Implement CLI"})
        return m

    def test_sec01b2_read_only_preview_has_no_worker_effect(self):
        from mission_authority import permits_worker
        m=self.prepare(False)
        self.assertEqual(m["worker_authority"]["effects"],[])
        self.assertFalse(permits_worker(m,1))
        self.assertEqual(self.store.preview_admission(self.policy,self.facts)["outcome"],"eligible_preview")
        self.assertIsNone(self.store.reserve_dispatch(self.policy,self.facts))

    def test_sec01b2_typed_contract_blocks_changed_grant_before_reservation(self):
        import json
        m=self.prepare()
        self.assertEqual(m["worker_authority"]["effects"],["github.develop_isolated"])
        with closing(self.journal._connect()) as db, db:
            raw=json.loads(db.execute("SELECT grant_body FROM missions WHERE mission_id=?",
                (m["mission_id"],)).fetchone()[0])
            raw["max_tasks"]+=1
            db.execute("UPDATE missions SET grant_body=? WHERE mission_id=?",
                (json.dumps(raw),m["mission_id"]))
        self.assertIsNone(self.store.reserve_dispatch(self.policy,self.facts))
        self.assertEqual(self.store.latest(self.policy)["end_reason"],"mission_worker_authority_invalid")

    def test_sec01b2_legacy_worker_gate_requires_execution_grant_after_binding(self):
        import json
        m=self.prepare()
        r=self.store.reserve_dispatch(self.policy,self.facts)
        self.assertTrue(self.store.bind_dispatch(m["mission_id"],r["dispatch"]["branch"],42))
        with closing(self.journal._connect()) as db, db:
            raw=json.loads(db.execute("SELECT grant_body FROM missions WHERE mission_id=?",
                (m["mission_id"],)).fetchone()[0])
            del raw["worker_authority"]
            raw["execution_grant"]=False
            db.execute("UPDATE missions SET grant_body=? WHERE mission_id=?",
                (json.dumps(raw),m["mission_id"]))
        self.assertFalse(self.store.begin_worker_turn(m["mission_id"],42,self.policy))
        self.assertEqual(self.store.latest(self.policy)["worker_turns"][0]["state"],"reserved")

    def test_sec01b2_continuation_modes_and_exact_limits(self):
        from mission_authority import contract,permits_worker,valid
        from mission_autonomous import AUTONOMOUS_GRANT
        m=self.prepare()
        self.assertTrue(permits_worker(m,1))
        self.assertFalse(permits_worker(m,2))
        integrated={**m,"base_required":True}
        integrated["worker_authority"]=contract(integrated)
        self.assertEqual(integrated["worker_authority"]["continuation"],"owner_amendment")
        self.assertTrue(permits_worker(integrated,2))
        self.assertFalse(permits_worker(integrated,3))
        integrated["autonomous_grant"]=dict(AUTONOMOUS_GRANT)
        integrated["worker_authority"]=contract(integrated)
        self.assertTrue(permits_worker(integrated,3))
        self.assertFalse(permits_worker(integrated,4))
        self.assertFalse(permits_worker(integrated,True))
        self.assertFalse(valid({**integrated,"worker_authority":None}))

    def test_reserve_bind_budget_and_no_replay(self):
        m = self.prepare()
        r = self.store.reserve_dispatch(self.policy, self.facts)
        self.assertEqual(r["used_tasks"], 1)
        self.assertEqual(r["used_worker_turns"], 1)
        self.assertIsNone(self.store.reserve_dispatch(self.policy, self.facts))
        branch = r["dispatch"]["branch"]
        self.assertTrue(self.store.bind_dispatch(m["mission_id"], branch, 42))
        self.assertFalse(self.store.bind_dispatch(m["mission_id"], branch, 43))
        self.store.finish_dispatch(m["mission_id"], work_status="completed")
        self.assertEqual(self.store.latest(self.policy)["dispatch"]["work_id"], 42)
        self.assertIsNone(self.store.reserve_dispatch(self.policy, self.facts))

    def test_preview_never_executes(self):
        self.prepare(False)
        self.assertIsNone(self.store.reserve_dispatch(self.policy, self.facts))

    def test_busy_then_reserve(self):
        self.prepare()
        self.assertIsNone(self.store.reserve_dispatch(self.policy, replace(self.facts, worker_busy=True)))
        self.assertIsNotNone(self.store.reserve_dispatch(self.policy, self.facts))

    def test_disabled_generation_and_revoke(self):
        m = self.prepare()
        self.assertIsNone(self.store.reserve_dispatch(replace(self.policy, execution_enabled=False), self.facts))
        self.store.revoke(m["mission_id"], owner_user_id=10, policy=self.policy)
        self.assertIsNone(self.store.reserve_dispatch(self.policy, self.facts))

    def test_restart_claim_is_not_replayed(self):
        self.prepare()
        self.store.reserve_dispatch(self.policy, self.facts)
        restarted = MissionStore(self.journal, clock=lambda: 10000)
        restarted.recover_dispatch()
        self.assertEqual(restarted.latest(self.policy)["dispatch"]["state"], "interrupted")
        self.assertIsNone(restarted.reserve_dispatch(self.policy, self.facts))

    def test_work_identity_and_no_amendment(self):
        w = WorkState(str(self.root / "work.json"), event_journal=self.journal)
        work_id = w.start("demo", repository="owner/repo", branch="branch",
                          mission_id="mission-test")
        self.assertFalse(w.add_amendment("extra", expected_id=work_id))
        self.assertEqual(w.feedback_snapshot(work_id)["mission_id"], "mission-test")
        self.assertEqual(self.journal.read()[0]["payload"]["mission_id"], "mission-test")

    def test_host_dispatch_once(self):
        self.prepare()
        host = Mock()
        host.config.mission_execution_enabled = True
        host.control = ControlState(str(self.root / "control.json"))
        host._shutdown.is_set.return_value = False
        host._run_permitted.return_value = True
        host._mission_policy.return_value = self.policy
        host.missions = self.store
        host.work = WorkState(str(self.root / "work.json"), event_journal=self.journal)
        host.progress = None
        import threading
        host._native_worker_lock = threading.Lock()
        host._start_managed_thread.side_effect = lambda t: (t.start(), t.join(5))
        def complete(payload, generation, **kw):
            host.work.finalize(payload[0], "completed", 1, "done")
        host._run_github_work.side_effect = complete
        AgentRelay._tick_mission_dispatch(host)
        AgentRelay._tick_mission_dispatch(host)
        self.assertEqual(host._run_github_work.call_count, 1)
        self.assertEqual(host._run_github_work.call_args.kwargs["delegation"], "direct")
        self.assertEqual(self.store.latest(self.policy)["dispatch"]["work_status"], "completed")

    def test_status_reports_returned_dispatch_without_replay(self):
        mission = self.prepare()
        reserved = self.store.reserve_dispatch(self.policy, self.facts)
        branch = reserved["dispatch"]["branch"]
        self.assertTrue(self.store.bind_dispatch(mission["mission_id"], branch, 11))
        self.store.finish_dispatch(mission["mission_id"], work_status="completed")
        host = Mock()
        host.bot_id = 5
        host.bot_username = "RagnaBot"
        host.config.chat_id = -123
        host.config.allowed_user_ids = frozenset({10})
        host.config.mission_allowed_user_ids = frozenset({10})
        host.config.peers = frozenset()
        host.config.peer_bot_ids = frozenset()
        host.missions = self.store
        host._mission_policy.return_value = self.policy
        message = {"chat": {"id": -123, "type": "supergroup"}, "message_id": 2,
                   "from": {"id": 10, "is_bot": False},
                   "text": "/mission@RagnaBot status"}
        self.assertTrue(AgentRelay._handle_mission_command(host, message))
        reply = host.api.call.call_args.args[1]["text"]
        self.assertIn("returned · Work #11 · completed", reply)
        self.assertIn(branch, reply)
        self.assertIn("задачи 1/3, исполнители 1/12", reply)
        self.assertIn("повтора не будет", reply)
        host.work.start.assert_not_called()
        host.client.send.assert_not_called()
        self.assertIsNone(self.store.reserve_dispatch(self.policy, self.facts))
