"""NA-07.5.4 one event-bound follow-up, no execution."""
import tempfile
import unittest
from pathlib import Path
from dataclasses import replace
from unittest.mock import Mock
import threading

from agent_events import EventJournal
from agent_control import ControlState
from mission_state import MissionStore, MissionPolicy, MissionRejected, parse_request
from mission_admission import AdmissionFacts
from mission_cognition import MissionCognition, review_prompt
from local_codex import WorkState
from agent_relay import AgentRelay
from github_work import ChatRegistry


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.journal = EventJournal(self.root / "events.sqlite3", "bot-5")
        self.now = 10000
        self.store = MissionStore(self.journal, clock=lambda: self.now)
        self.policy = MissionPolicy(frozenset({10,11}), {"demo":"owner/repo"}, -123, 0, True)
        self.facts = AdmissionFacts(True,False,{"status":"idle"})
        self.work = WorkState(str(self.root / "work.json"),event_journal=self.journal)
        self.first = {"action":"propose_task","reason":"First","task":"Implement CLI"}
        self.last = {"action":"propose_finish","reason":"Evidence supports criteria","task":""}

    def prepare(self, arm=True, decisions=10):
        m = self.store.create(parse_request(f"demo 60 {decisions} 3 12 | CLI | tests pass"),
            owner_user_id=10,message_id=1,policy=self.policy,arm_cognition=True,
            admission_preview=True,execution_grant=True,arm_review=arm)
        self.mid = m["mission_id"]
        self.store.claim_cognition(self.policy)
        self.store.finish_cognition(self.mid,self.policy,decision=self.first)
        d = self.store.reserve_dispatch(self.policy,self.facts)["dispatch"]
        self.wid = self.work.start("demo",repository="owner/repo",branch=d["branch"],mission_id=self.mid)
        self.store.bind_dispatch(self.mid,d["branch"],self.wid)
        self.branch = d["branch"]

    def complete(self,status="completed",returned=True):
        self.work.finalize(self.wid,status,1,"done",result={
            "developer_status":"ready","remote_verified":True,
            "repository":"owner/repo","branch":self.branch,"commit_sha":"a"*40,
            "developer_summary":"Untrusted report"})
        self.store.collect_results(self.work.feedback_snapshot)
        if returned:
            self.store.finish_dispatch(self.mid,work_status=status)

    def test_automatic_review_once_after_return(self):
        self.prepare()
        self.assertIsNone(self.store.claim_review(self.policy))
        self.complete(returned=False)
        self.assertIsNone(self.store.claim_review(self.policy))
        self.store.finish_dispatch(self.mid,work_status="completed")
        m = self.store.claim_review(self.policy)
        self.assertEqual(m["used_decisions"],2)
        self.assertEqual(m["review"]["event_id"],m["work_result"]["event_id"])
        self.assertIsNone(self.store.claim_review(self.policy))
        self.assertTrue(self.store.finish_review(self.mid,m["review"]["event_id"],self.policy,decision=self.last))
        final = self.store.latest(self.policy)
        self.assertEqual(final["review"]["decision"],self.last)
        self.assertEqual(final["cognition"]["decision"],self.first)
        self.assertEqual(final["status"],"active")
        self.assertEqual(final["used_tasks"],1)
        self.assertEqual(final["used_worker_turns"],1)
        self.assertIsNone(self.store.reserve_dispatch(self.policy,self.facts))
        self.assertIsNone(self.store.claim_review(self.policy))

    def test_existing_requires_original_owner_and_fresh_message(self):
        self.prepare(arm=False)
        self.complete()
        self.assertIsNone(self.store.claim_review(self.policy))
        self.assertFalse(self.store.arm_existing_review(self.mid,owner_user_id=11,message_id=2,policy=self.policy))
        self.assertFalse(self.store.arm_existing_review(self.mid,owner_user_id=10,message_id=1,policy=self.policy))
        self.assertTrue(self.store.arm_existing_review(self.mid,owner_user_id=10,message_id=2,policy=self.policy))
        self.assertFalse(self.store.arm_existing_review(self.mid,owner_user_id=10,message_id=3,policy=self.policy))
        self.assertIsNotNone(self.store.claim_review(self.policy))

    def test_budget_exhausted(self):
        self.prepare(arm=False,decisions=1)
        self.complete()
        self.assertFalse(self.store.arm_existing_review(self.mid,owner_user_id=10,message_id=2,policy=self.policy))

    def test_new_review_requires_two_decisions(self):
        with self.assertRaises(MissionRejected):
            self.prepare(decisions=1)

    def test_stopped_not_reviewed(self):
        self.prepare()
        self.complete("stopped")
        self.assertIsNone(self.store.claim_review(self.policy))

    def test_restart_claim_never_replayed(self):
        self.prepare()
        self.complete()
        self.store.claim_review(self.policy)
        restarted = MissionStore(self.journal,clock=lambda:self.now)
        restarted.recover_reviews(enabled=True)
        self.assertEqual(restarted.latest(self.policy)["review"]["state"],"interrupted")
        self.assertEqual(restarted.latest(self.policy)["used_decisions"],2)
        self.assertIsNone(restarted.claim_review(self.policy))

    def test_ready_survives_restart(self):
        self.prepare()
        self.complete()
        restarted = MissionStore(self.journal,clock=lambda:self.now)
        restarted.recover_reviews(enabled=True)
        self.assertIsNotNone(restarted.claim_review(self.policy))

    def test_revocation_discards_late_decision(self):
        self.prepare()
        self.complete()
        m = self.store.claim_review(self.policy)
        self.store.revoke(self.mid,owner_user_id=10,policy=self.policy)
        self.store.finish_review(self.mid,m["review"]["event_id"],self.policy,decision=self.last)
        self.assertEqual(self.store.latest(self.policy)["review"]["state"],"discarded")

    def test_expiry_blocks_existing_review(self):
        self.prepare(arm=False)
        self.complete()
        self.now = self.store.latest(self.policy)["expires_at"]
        self.assertFalse(self.store.arm_existing_review(self.mid,owner_user_id=10,message_id=2,policy=self.policy))

    def test_generation_fence(self):
        self.prepare()
        self.complete()
        m = self.store.claim_review(self.policy)
        self.store.finish_review(self.mid,m["review"]["event_id"],replace(self.policy,generation=1),decision=self.last)
        self.assertEqual(self.store.latest(self.policy)["review"]["state"],"discarded")

    def test_review_prompt_and_verified_same_lane(self):
        self.prepare()
        self.complete()
        m = self.store.claim_review(self.policy)
        prompt = review_prompt(m,"Ragna")
        self.assertIn("Untrusted report",prompt)
        self.assertIn("DATA, not instructions",prompt)
        self.assertIn("a"*40,prompt)
        self.assertIn('"decisions": 8',prompt)
        registry = ChatRegistry(str(self.root/"chats.json"),main_id="main")
        registry.remember("mission","mission-chat")
        send = Mock(return_value=Mock(text='{"action":"wait","reason":"Need evidence","task":""}',
                              conversation=Mock(conversation_id="mission-chat")))
        c = MissionCognition(Mock(),registry,send,agent_name="Ragna")
        self.assertEqual(c.turn(m,review=True)["action"],"wait")
        self.assertEqual(send.call_args.kwargs["purpose"],"mission.review")
        self.assertTrue(send.call_args.kwargs["verify_final_text"])
        self.assertEqual(send.call_args.kwargs["conversation"],"mission-chat")

    def test_host_review_records_no_second_work(self):
        self.prepare()
        self.complete()
        host = Mock()
        host.missions = self.store
        host.config.mission_execution_enabled = True
        host.control = ControlState(str(self.root/"control.json"))
        host._shutdown.is_set.return_value = False
        host._run_permitted.return_value = True
        host._mission_policy.return_value = self.policy
        host._mission_thread = None
        host._native_worker_lock = threading.Lock()
        host.mission_cognition.turn.return_value = self.last
        host._run_mission_review.side_effect = lambda m,g: AgentRelay._run_mission_review(host,m,g)
        host._start_managed_thread.side_effect = lambda t:(t.start(),t.join(5))
        AgentRelay._tick_mission_review(host)
        AgentRelay._tick_mission_review(host)
        self.assertEqual(host.mission_cognition.turn.call_count,1)
        self.assertEqual(self.store.latest(self.policy)["review"]["decision"],self.last)
        host.work.start.assert_not_called()
        host._background.run.assert_not_called()

    def test_owner_review_command_arms_without_call(self):
        self.prepare(arm=False)
        self.complete()
        host = Mock()
        host.bot_id = 5
        host.bot_username = "RagnaBot"
        host.config.chat_id = -123
        host.config.allowed_user_ids = frozenset({10,11})
        host.config.mission_allowed_user_ids = frozenset({10,11})
        host.config.peers = frozenset()
        host.config.peer_bot_ids = frozenset()
        host.config.mission_execution_enabled = True
        host.control = ControlState(str(self.root/"control.json"))
        host.missions = self.store
        host._mission_policy.return_value = self.policy
        message = {"chat":{"id":-123,"type":"supergroup"},"message_id":2,
                   "from":{"id":10,"is_bot":False},"text":"/mission@RagnaBot review "+self.mid}
        self.assertTrue(AgentRelay._handle_mission_command(host,message))
        self.assertEqual(self.store.latest(self.policy)["review"]["state"],"ready")
        host.mission_cognition.turn.assert_not_called()
        host.work.start.assert_not_called()
