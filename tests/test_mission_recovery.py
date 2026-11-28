"""NA-07.6.2.1: classified cognition failures and bounded recovery."""
import tempfile
import unittest
from pathlib import Path
from dataclasses import replace
from unittest.mock import Mock
from agent_events import EventJournal
from agent_control import ControlState
from mission_state import MissionStore, MissionPolicy, parse_request, MissionRejected
from mission_cognition import MissionCognition, CognitionFailure, parse_decision
from mission_admission import AdmissionFacts
from local_codex import WorkState
from github_work import ChatRegistry
from agent_relay import AgentRelay


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.journal = EventJournal(self.root/"events.sqlite3","bot-5")
        self.now = 10000
        self.store = MissionStore(self.journal,clock=lambda:self.now)
        self.policy = MissionPolicy(frozenset({10,11}),{"demo":"owner/repo"},-123,0,True)
        self.first = {"action":"propose_task","reason":"first","task":"Implement CLI"}
        self.last = {"action":"propose_finish","reason":"verified","task":""}

    def create(self, *, auto=True, decisions=10):
        m = self.store.create(parse_request(f"demo 60 {decisions} 3 12 | CLI | tests pass"),
            owner_user_id=10,message_id=1,policy=self.policy,arm_cognition=True,
            admission_preview=True,execution_grant=True,arm_review=True,format_recovery=auto)
        self.mid = m["mission_id"]
        self.store.claim_cognition(self.policy)

    def review(self, *, auto=True, decisions=10, reason="format_task"):
        self.create(auto=auto,decisions=decisions)
        self.store.finish_cognition(self.mid,self.policy,decision=self.first)
        m = self.store.reserve_dispatch(self.policy,AdmissionFacts(True,False,{"status":"idle"}))
        self.branch = m["dispatch"]["branch"]
        self.work = WorkState(str(self.root/"work.json"),event_journal=self.journal)
        self.wid = self.work.start("demo",repository="owner/repo",branch=self.branch,mission_id=self.mid)
        self.store.bind_dispatch(self.mid,self.branch,self.wid)
        self.work.finalize(self.wid,"needs_review",1,"failed",result={
            "developer_status":"ready","remote_verified":True,"repository":"owner/repo",
            "branch":self.branch,"commit_sha":"a"*40})
        self.store.finish_dispatch(self.mid,work_status="needs_review")
        self.store.collect_results(self.work.feedback_snapshot)
        claimed = self.store.claim_review(self.policy)
        self.event = claimed["review"]["event_id"]
        self.store.finish_review(self.mid,self.event,self.policy,reason=reason)

    def test_parser_classifies_without_raw_content(self):
        cases = [
            (None,"format_length"),("x"*10001,"format_length"),
            ("not JSON","format_json"),
            ('{"action":"wait","action":"escalate","reason":"a","task":""}',"format_json"),
            ('{"action":"wait","reason":"a"}',"format_fields"),
            ('{"action":"start_work","reason":"a","task":""}',"format_action"),
            ('{"action":"wait","reason":"","task":""}',"format_reason"),
            ('{"action":"propose_task","reason":"a","task":""}',"format_task"),
        ]
        for value,code in cases:
            with self.subTest(code=code), self.assertRaises(CognitionFailure) as e:
                parse_decision(value)
            self.assertEqual(e.exception.code,code)
            self.assertEqual(str(e.exception),code)

    def test_initial_format_recovery_charged_once(self):
        self.create()
        self.store.finish_cognition(self.mid,self.policy,reason="format_json")
        self.assertEqual(self.store.latest(self.policy)["used_decisions"],1)
        m = self.store.claim_recovery(self.policy)
        self.assertEqual(m["used_decisions"],2)
        self.assertEqual(m["recovery_attempt"]["phase"],"initial")
        self.assertIsNone(self.store.claim_recovery(self.policy))
        self.assertTrue(self.store.finish_recovery(self.mid,"initial",None,self.policy,decision=self.first))
        final = self.store.latest(self.policy)
        self.assertEqual(final["cognition"]["decision"],self.first)
        self.assertEqual(final["recoveries"][0]["original_reason"],"format_json")
        self.assertEqual(final["recoveries"][0]["state"],"observed")
        self.assertEqual(final["used_worker_turns"],0)
        self.assertIsNotNone(self.store.reserve_dispatch(self.policy,AdmissionFacts(True,False,{"status":"idle"})))

    def test_review_recovery_event_bound_no_new_execution(self):
        self.review()
        m = self.store.claim_recovery(self.policy)
        self.assertEqual(m["used_decisions"],3)
        self.assertEqual(m["recovery_attempt"]["event_id"],self.event)
        self.assertFalse(self.store.finish_recovery(self.mid,"review","wrong",self.policy,decision=self.last))
        self.assertTrue(self.store.finish_recovery(self.mid,"review",self.event,self.policy,decision=self.last))
        final = self.store.latest(self.policy)
        self.assertEqual(final["review"]["decision"],self.last)
        self.assertEqual(final["status"],"active")
        self.assertEqual(final["used_tasks"],1)
        self.assertEqual(final["used_worker_turns"],1)
        self.assertIsNone(self.store.reserve_dispatch(self.policy,AdmissionFacts(True,False,{"status":"idle"})))
        self.assertIsNone(self.store.claim_recovery(self.policy))

    def test_failed_recovery_not_recursive(self):
        self.review()
        self.store.claim_recovery(self.policy)
        self.store.finish_recovery(self.mid,"review",self.event,self.policy,reason="format_json")
        m = self.store.latest(self.policy)
        self.assertEqual(m["review"]["state"],"failed")
        self.assertEqual(m["recoveries"][0]["reason"],"format_json")
        self.assertIsNone(self.store.claim_recovery(self.policy))
        self.assertFalse(self.store.arm_review_recovery(self.mid,owner_user_id=10,message_id=2,policy=self.policy))

    def test_legacy_explicit_original_owner_only(self):
        self.review(auto=False,reason="turn_failed")
        self.assertIsNone(self.store.claim_recovery(self.policy))
        self.assertFalse(self.store.arm_review_recovery(self.mid,owner_user_id=11,message_id=2,policy=self.policy))
        self.assertFalse(self.store.arm_review_recovery(self.mid,owner_user_id=10,message_id=1,policy=self.policy))
        self.assertTrue(self.store.arm_review_recovery(self.mid,owner_user_id=10,message_id=2,policy=self.policy))
        self.assertFalse(self.store.arm_review_recovery(self.mid,owner_user_id=10,message_id=3,policy=self.policy))
        self.assertEqual(self.store.claim_recovery(self.policy)["used_decisions"],3)

    def test_budget_exhaustion(self):
        self.review(decisions=2)
        self.assertIsNone(self.store.claim_recovery(self.policy))
        self.assertFalse(self.store.arm_review_recovery(self.mid,owner_user_id=10,message_id=2,policy=self.policy))

    def test_transport_and_identity_never_auto_retry(self):
        self.review(reason="identity_failed")
        self.assertIsNone(self.store.claim_recovery(self.policy))
        self.assertFalse(self.store.arm_review_recovery(self.mid,owner_user_id=10,message_id=2,policy=self.policy))

    def test_restart_claim_never_replayed(self):
        self.review()
        self.store.claim_recovery(self.policy)
        r = MissionStore(self.journal,clock=lambda:self.now)
        r.recover_recovery(enabled=True)
        self.assertEqual(r.latest(self.policy)["recoveries"][0]["state"],"interrupted")
        self.assertEqual(r.latest(self.policy)["used_decisions"],3)
        self.assertIsNone(r.claim_recovery(self.policy))

    def test_ready_survives_restart(self):
        self.review()
        r = MissionStore(self.journal,clock=lambda:self.now)
        r.recover_recovery(enabled=True)
        self.assertEqual(r.claim_recovery(self.policy)["used_decisions"],3)

    def test_revoke_and_generation_fence(self):
        self.review()
        self.store.claim_recovery(self.policy)
        self.store.finish_recovery(self.mid,"review",self.event,replace(self.policy,generation=1),decision=self.last)
        m = self.store.latest(replace(self.policy,generation=1))
        self.assertEqual(m["recoveries"][0]["state"],"discarded")
        self.assertIsNone(m["review"]["decision"])

    def test_cwa_failure_classification_and_recovery_prompt(self):
        self.review()
        m = self.store.claim_recovery(self.policy)
        registry = ChatRegistry(str(self.root/"chats.json"),main_id="main")
        registry.remember("mission","mission-chat")
        send = Mock()
        c = MissionCognition(Mock(),registry,send,agent_name="Ragna")
        send.side_effect = TimeoutError("private message")
        with self.assertRaises(CognitionFailure) as e:
            c.turn(m,review=True)
        self.assertEqual(e.exception.code,"transport_failed")
        send.side_effect = None
        send.return_value = Mock(text="invalid",conversation=Mock(conversation_id="other"))
        with self.assertRaises(CognitionFailure) as e:
            c.turn(m,review=True)
        self.assertEqual(e.exception.code,"identity_failed")
        send.return_value.conversation.conversation_id = "mission-chat"
        with self.assertRaises(CognitionFailure) as e:
            c.turn(m,review=True)
        self.assertEqual(e.exception.code,"format_json")
        send.return_value.text = '{"action":"wait","reason":"need evidence","task":""}'
        self.assertEqual(c.turn(m,review=True)["action"],"wait")
        self.assertEqual(send.call_args.kwargs["purpose"],"mission.review.recovery")
        self.assertTrue(send.call_args.kwargs["verify_final_text"])
        self.assertIn("Previous attempt failed: format_task",send.call_args.args[0])

    def test_host_recovery_one_turn_no_worker(self):
        self.review()
        m = self.store.claim_recovery(self.policy)
        host = Mock()
        host.missions = self.store
        host.control = ControlState(str(self.root/"control.json"))
        host._shutdown.is_set.return_value = False
        host._run_permitted.return_value = True
        host._mission_policy.return_value = self.policy
        host.mission_cognition.turn.return_value = self.last
        AgentRelay._run_mission_recovery(host,m,0)
        self.assertEqual(self.store.latest(self.policy)["review"]["decision"],self.last)
        host.mission_cognition.turn.assert_called_once_with(m,review=True)
        host.work.start.assert_not_called()
        host._background.run.assert_not_called()

    def test_manual_command_arms_only(self):
        self.review(auto=False,reason="turn_failed")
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
                   "from":{"id":10,"is_bot":False},"text":"/mission@RagnaBot retry-review "+self.mid}
        self.assertTrue(AgentRelay._handle_mission_command(host,message))
        self.assertEqual(self.store.latest(self.policy)["recoveries"][0]["state"],"ready")
        host.mission_cognition.turn.assert_not_called()
        host.work.start.assert_not_called()
