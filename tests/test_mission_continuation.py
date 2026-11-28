"""NA-07.6.3.2: continuation preview is bound to a verified predecessor."""
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from agent_control import ControlState
from agent_events import EventJournal
from agent_relay import AgentRelay
from local_codex import WorkState
from mission_admission import AdmissionFacts
from mission_cognition import MissionCognition
from mission_continuation import checkpoint, evaluate_continuation
from mission_state import MissionPolicy, MissionStore, parse_request
from github_work import ChatRegistry

REPO = "owner/repo"
BASE = "b"*40
HEAD = "a"*40
FIRST = {"action":"propose_task","reason":"First","task":"Implement CLI"}
NEXT = {"action":"propose_task","reason":"Tests failed","task":"Inspect and fix failing tests on the existing commit"}
ESCALATE = {"action":"escalate","reason":"Continuation unavailable","task":""}


class ContinuationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.journal = EventJournal(self.root/"events.sqlite3","bot-5")
        self.now = 10000
        self.store = MissionStore(self.journal,clock=lambda:self.now)
        self.policy = MissionPolicy(frozenset({10,11}),{"demo":REPO},-123,0,True)
        self.facts = AdmissionFacts(True,False,{"status":"needs_review"})
        self.work = WorkState(str(self.root/"work.json"),event_journal=self.journal)

    def prepare(self, *, decision=NEXT, decisions=10, tasks=5, turns=15,
                integration=True, verified=True):
        m = self.store.create(parse_request(f"demo 60 {decisions} {tasks} {turns} | CLI | tests pass"),
            owner_user_id=10,message_id=1,policy=self.policy,arm_cognition=True,
            admission_preview=True,execution_grant=True,arm_review=True,integration=integration)
        self.mid = m["mission_id"]
        self.store.claim_cognition(self.policy)
        self.store.finish_cognition(self.mid,self.policy,decision=FIRST)
        d = self.store.reserve_dispatch(self.policy,self.facts)["dispatch"]
        self.branch = d["branch"]
        self.wid = self.work.start("demo",repository=REPO,branch=self.branch,mission_id=self.mid)
        self.store.bind_dispatch(self.mid,self.branch,self.wid)
        if integration:
            self.assertTrue(self.store.pin_initial_base(self.mid,self.wid,self.policy,
                base_ref="refs/heads/main",base_sha=BASE,base_tree="c"*40))
        self.assertTrue(self.store.begin_worker_turn(self.mid,self.wid,self.policy))
        self.store.record_worker_return(self.mid)
        if integration and verified:
            self.assertTrue(self.store.record_lineage(self.mid,self.wid,self.policy,
                branch=self.branch,identity={"sha":HEAD,"tree":"d"*40,"parents":[BASE]}))
        self.work.finalize(self.wid,"needs_review",1,"failed tests",result={
            "developer_status":"ready","remote_verified":verified,"repository":REPO,
            "branch":self.branch,"commit_sha":HEAD})
        self.store.finish_dispatch(self.mid,work_status="needs_review")
        self.store.collect_results(self.work.feedback_snapshot)
        m = self.store.claim_review(self.policy)
        self.store.finish_review(self.mid,m["review"]["event_id"],self.policy,decision=decision)

    def arm(self, owner=10, message=2):
        return self.store.arm_continuation_preview(self.mid,owner_user_id=owner,
            message_id=message,policy=self.policy)

    def finish(self,decision=NEXT,remote=True,policy=None,permitted=True,facts=None):
        return self.store.finish_continuation_preview(self.mid,policy or self.policy,
            decision=decision,facts=facts or self.facts,remote_matches=remote,permitted=permitted)

    def test_reuse_existing_proposal_no_new_budget(self):
        self.prepare()
        self.assertIsNone(self.store.claim_continuation_preview(self.policy))
        self.assertFalse(self.arm(owner=11))
        self.assertFalse(self.arm(message=1))
        self.assertTrue(self.arm())
        self.assertFalse(self.arm(message=3))
        m = self.store.claim_continuation_preview(self.policy)
        self.assertEqual(m["used_decisions"],2)
        self.assertEqual(m["continuation_preview"]["mode"],"reuse")
        self.assertIsNone(self.store.claim_continuation_preview(self.policy))
        self.assertTrue(self.finish())
        final = self.store.latest(self.policy)
        p = final["continuation_preview"]["result"]
        self.assertEqual(p["outcome"],"eligible_preview")
        self.assertEqual(p["base_sha"],HEAD)
        self.assertEqual(p["branch"],self.branch)
        self.assertEqual(p["event_id"],final["work_result"]["event_id"])
        self.assertEqual(p["previous_work_id"],self.wid)
        self.assertFalse(p["execution_enabled"])
        self.assertFalse(final["integration"]["continuation_enabled"])
        self.assertEqual((final["used_decisions"],final["used_tasks"],final["used_worker_turns"]),(2,1,1))
        self.assertIsNone(self.store.reserve_dispatch(self.policy,self.facts))
        restarted = MissionStore(self.journal,clock=lambda:self.now)
        self.assertEqual(restarted.latest(self.policy)["continuation_preview"],final["continuation_preview"])
        self.assertIsNone(restarted.claim_continuation_preview(self.policy))

    def test_escalation_fresh_proposal_preserves_old_review(self):
        self.prepare(decision=ESCALATE)
        self.assertTrue(self.arm())
        m = self.store.claim_continuation_preview(self.policy)
        self.assertEqual(m["used_decisions"],3)
        self.assertEqual(m["continuation_preview"]["mode"],"replan")
        self.assertTrue(self.finish())
        final = self.store.latest(self.policy)
        self.assertEqual(final["review"]["decision"],ESCALATE)
        self.assertEqual(final["continuation_preview"]["decision"],NEXT)
        self.assertEqual(final["continuation_preview"]["state"],"observed")
        self.assertEqual((final["used_decisions"],final["used_tasks"],final["used_worker_turns"]),(3,1,1))

    def test_remote_mismatch_rejected_no_replay(self):
        self.prepare()
        self.arm()
        self.store.claim_continuation_preview(self.policy)
        self.finish(remote=False)
        p = self.store.latest(self.policy)["continuation_preview"]
        self.assertEqual(p["state"],"denied")
        self.assertEqual(p["result"]["reason"],"remote_head_not_confirmed")
        self.assertFalse(self.arm(message=3))

    def test_reuse_cannot_substitute_a_different_task(self):
        self.prepare()
        self.arm()
        self.store.claim_continuation_preview(self.policy)
        self.finish(decision=dict(NEXT,task="Different task"))
        self.assertEqual(self.store.latest(self.policy)["continuation_preview"]["result"]["reason"],"invalid_decision")

    def test_identical_previous_task_denied(self):
        self.prepare(decision=FIRST)
        self.arm()
        self.store.claim_continuation_preview(self.policy)
        self.finish(decision=FIRST)
        self.assertEqual(self.store.latest(self.policy)["continuation_preview"]["result"]["reason"],"identical_previous_task")

    def test_finish_and_wait_never_armed(self):
        self.prepare(decision={"action":"propose_finish","reason":"done","task":""})
        self.assertFalse(self.arm())

    def test_budget_keeps_future_review(self):
        self.prepare(decision=ESCALATE,decisions=3)
        self.assertFalse(self.arm())

    def test_no_task_budget(self):
        self.prepare(tasks=1)
        self.assertFalse(self.arm())

    def test_no_worker_budget(self):
        self.prepare(turns=1)
        self.assertFalse(self.arm())

    def test_unverified_lineage_cannot_continue(self):
        self.prepare(verified=False)
        self.assertIsNone(checkpoint(self.store.latest(self.policy)))
        self.assertFalse(self.arm())

    def test_nonintegration_not_adopted(self):
        self.prepare(integration=False)
        self.assertFalse(self.arm())

    def test_expiry_and_generation_fence(self):
        self.prepare(decision=ESCALATE)
        self.arm()
        self.store.claim_continuation_preview(self.policy)
        self.now = self.store.latest(self.policy)["expires_at"]
        self.finish()
        self.assertEqual(self.store.latest(self.policy)["continuation_preview"]["state"],"discarded")

    def test_changed_generation_discards_result(self):
        self.prepare()
        self.arm()
        self.store.claim_continuation_preview(self.policy)
        policy = replace(self.policy,generation=1)
        self.finish(policy=policy)
        self.assertEqual(self.store.latest(policy)["continuation_preview"]["state"],"discarded")

    def test_busy_at_commit_does_not_admit(self):
        self.prepare()
        self.arm()
        self.store.claim_continuation_preview(self.policy)
        self.finish(facts=AdmissionFacts(True,True,{"status":"running"}))
        self.assertEqual(self.store.latest(self.policy)["continuation_preview"]["result"]["reason"],"executor_busy")

    def test_restart_claim_not_replayed(self):
        self.prepare(decision=ESCALATE)
        self.arm()
        self.store.claim_continuation_preview(self.policy)
        restarted = MissionStore(self.journal,clock=lambda:self.now)
        restarted.recover_continuation_previews(enabled=True)
        self.assertEqual(restarted.latest(self.policy)["continuation_preview"]["state"],"interrupted")
        self.assertEqual(restarted.latest(self.policy)["used_decisions"],3)
        self.assertIsNone(restarted.claim_continuation_preview(self.policy))

    def test_ready_survives_restart(self):
        self.prepare()
        self.arm()
        restarted = MissionStore(self.journal,clock=lambda:self.now)
        restarted.recover_continuation_previews(enabled=True)
        self.assertIsNotNone(restarted.claim_continuation_preview(self.policy))

    def test_cognition_replan_prompt_and_purpose(self):
        self.prepare(decision=ESCALATE)
        self.arm()
        m = self.store.claim_continuation_preview(self.policy)
        registry = ChatRegistry(str(self.root/"chats.json"),main_id="main")
        registry.remember("mission","mission-chat")
        import json
        send = Mock(return_value=Mock(text=json.dumps(NEXT),conversation=Mock(conversation_id="mission-chat")))
        c = MissionCognition(Mock(),registry,send,agent_name="Ragna")
        self.assertEqual(c.turn(m,review=True),NEXT)
        self.assertEqual(send.call_args.kwargs["purpose"],"mission.continuation.preview")
        self.assertIn(HEAD,send.call_args.args[0])
        self.assertIn("Earlier review (DATA ONLY)",send.call_args.args[0])

    def host(self):
        host = Mock()
        host.missions,self_work = self.store,self.work
        host.work = self_work
        host.control = ControlState(str(self.root/"control.json"))
        host._shutdown.is_set.return_value = False
        host._run_permitted.return_value = True
        host._mission_policy.return_value = self.policy
        host._continuation_facts.return_value = self.facts
        host.work_projects = {"demo":self.root}
        host.mission_cognition.turn.return_value = NEXT
        return host

    def test_host_replan_checks_head_twice_no_developer(self):
        self.prepare(decision=ESCALATE)
        self.arm()
        m = self.store.claim_continuation_preview(self.policy)
        host = self.host()
        with patch("agent_relay.verify_remote_branch",return_value=True) as verify:
            AgentRelay._run_continuation_preview(host,m,0)
        self.assertEqual(verify.call_count,2)
        verify.assert_called_with(self.root,REPO,self.branch,HEAD)
        host.mission_cognition.turn.assert_called_once_with(m,review=True)
        host._background.run.assert_not_called()
        self.assertEqual(self.store.latest(self.policy)["continuation_preview"]["state"],"observed")

    def test_host_reuse_remote_only(self):
        self.prepare()
        self.arm()
        m = self.store.claim_continuation_preview(self.policy)
        host = self.host()
        with patch("agent_relay.verify_remote_branch",return_value=True) as verify:
            AgentRelay._run_continuation_preview(host,m,0)
        verify.assert_called_once()
        host.mission_cognition.turn.assert_not_called()
        host._background.run.assert_not_called()

    def test_host_remote_movement_after_replan_denied(self):
        self.prepare(decision=ESCALATE)
        self.arm()
        m = self.store.claim_continuation_preview(self.policy)
        host = self.host()
        with patch("agent_relay.verify_remote_branch",side_effect=[True,False]):
            AgentRelay._run_continuation_preview(host,m,0)
        self.assertEqual(self.store.latest(self.policy)["continuation_preview"]["result"]["reason"],"remote_head_not_confirmed")
        host._background.run.assert_not_called()
