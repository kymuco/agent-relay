"""NA-07.6.3.4.3: explicit immutable grant, read-only continuation admission."""
import copy
import json
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from agent_control import ControlState
from agent_events import EventJournal
from agent_relay import AgentRelay
from local_codex import WorkState
from mission_admission import AdmissionFacts
from mission_autonomous import AUTONOMOUS_GRANT, evaluate_autonomous
from mission_state import MissionStore, MissionPolicy, MissionRejected, parse_request
import test_mission_second_task as fixture


class AutonomousGrantTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.journal=EventJournal(self.root/"events.sqlite3","bot-5")
        self.now=10000
        self.store=MissionStore(self.journal,clock=lambda:self.now)
        self.policy=MissionPolicy(frozenset({10,11}),{"demo":fixture.REPO},-123,0,True)
        self.work=WorkState(str(self.root/"work.json"),event_journal=self.journal)
        self.facts=fixture.FACTS

    def create(self,autonomous=True,limits="60 10 5 15",**kw):
        args=dict(owner_user_id=10,message_id=1,policy=self.policy,arm_cognition=True,
            admission_preview=True,execution_grant=True,arm_review=True,integration=True,
            autonomous=autonomous)
        args.update(kw)
        m=self.store.create(parse_request("demo "+limits+" | CLI | tests pass"),**args)
        self.mid=m["mission_id"]
        return m

    def complete(self,decision=fixture.REPAIR,autonomous=True,limits="60 10 5 15",verified=True):
        self.create(autonomous=autonomous,limits=limits)
        self.store.claim_cognition(self.policy)
        self.store.finish_cognition(self.mid,self.policy,decision=fixture.FIRST)
        d=self.store.reserve_dispatch(self.policy,self.facts)["dispatch"]
        self.branch=d["branch"]
        self.wid=self.work.start("demo",repository=fixture.REPO,branch=self.branch,
            proposal_id=d["proposal_sha256"],task=fixture.FIRST["task"],
            delegation="direct",mission_id=self.mid)
        self.assertTrue(self.store.bind_dispatch(self.mid,self.branch,self.wid))
        self.assertTrue(self.store.pin_initial_base(self.mid,self.wid,self.policy,
            base_ref="refs/heads/main",base_sha=fixture.BASE,base_tree="c"*40))
        self.assertTrue(self.store.begin_worker_turn(self.mid,self.wid,self.policy))
        self.store.record_worker_return(self.mid)
        if verified:
            self.assertTrue(self.store.record_lineage(self.mid,self.wid,self.policy,branch=self.branch,
                identity={"sha":fixture.HEAD,"tree":"d"*40,"parents":[fixture.BASE]}))
        self.work.finalize(self.wid,"needs_review",1,"failed",result=dict(developer_status="ready",
            remote_verified=True,repository=fixture.REPO,branch=self.branch,commit_sha=fixture.HEAD))
        self.store.finish_dispatch(self.mid,work_status="needs_review")
        self.store.collect_results(self.work.feedback_snapshot)
        m=self.store.claim_review(self.policy)
        self.assertIsNotNone(m)
        self.store.finish_review(self.mid,m["review"]["event_id"],self.policy,decision=decision)
        return self.store.latest(self.policy)

    def preview(self,facts=None,policy=None):
        return self.store.autonomous_preview(policy or self.policy,facts or self.facts)

    def test_grant_only_explicit_and_immutable(self):
        m=self.create()
        self.assertEqual(m["autonomous_grant"],AUTONOMOUS_GRANT)
        self.assertFalse(m["execution_enabled"])
        self.assertEqual(self.preview()["reason"],"initial_task_not_returned")
        with closing(self.journal._connect()) as db:
            body=db.execute("SELECT grant_body FROM missions").fetchone()[0]
        r=MissionStore(self.journal,clock=lambda:self.now)
        self.assertEqual(r.latest(self.policy),m)
        with closing(self.journal._connect()) as db:
            self.assertEqual(db.execute("SELECT grant_body FROM missions").fetchone()[0],body)

    def test_requires_integrated_execution_and_owner(self):
        for kw in (dict(integration=False),dict(execution_grant=False),
                   dict(arm_review=False),dict(arm_cognition=False),
                   dict(owner_user_id=999),dict(policy=replace(self.policy,execution_enabled=False))):
            with self.subTest(kw=kw),self.assertRaises(MissionRejected):
                self.create(**kw)
        self.assertIsNone(self.store.latest(self.policy))

    def test_old_grant_never_upgraded(self):
        m=self.complete(autonomous=False)
        self.assertNotIn("autonomous_grant",m)
        self.assertEqual(self.preview()["reason"],"autonomous_grant_absent")

    def test_exact_candidate_no_reservation_or_remote_claim(self):
        before=self.complete()
        p=self.preview()
        self.assertEqual(p["outcome"],"eligible_preview")
        self.assertEqual(p["base_sha"],fixture.HEAD)
        self.assertEqual(p["task_no"],2)
        self.assertEqual(p["previous_work_id"],self.wid)
        self.assertEqual(p["previous_event_id"],before["work_result"]["event_id"])
        self.assertEqual(p["decision"],fixture.REPAIR)
        self.assertFalse(p["execution_enabled"])
        self.assertFalse(p["remote_checked"])
        self.assertEqual(p,self.preview())
        self.assertEqual(self.store.latest(self.policy),before)
        self.assertIsNone(self.store.reserve_dispatch(self.policy,self.facts))
        self.assertIsNone(self.store.reserve_second_task(self.policy,self.facts))
        self.assertFalse(self.store.arm_continuation_preview(self.mid,owner_user_id=10,
            message_id=2,policy=self.policy))
        self.assertFalse(self.store.arm_second_task(self.mid,owner_user_id=10,message_id=3,
            policy=self.policy))

    def test_stop_decisions(self):
        # One real completed mission, vary only the read-only test snapshot.
        m=self.complete()
        for action in ("propose_finish","wait","escalate"):
            t=copy.deepcopy(m)
            t["task_ledger"][-1]["review"]["decision"]={"action":action,"reason":"stop","task":""}
            p=evaluate_autonomous(t,self.policy,self.facts,now=self.now)
            self.assertEqual((p["outcome"],p["reason"]),("stop",action))
            self.assertFalse(p["execution_enabled"])

    def test_each_budget_requires_capacity_including_future_review(self):
        m=self.complete()
        for kind in ("decisions","tasks","worker_turns"):
            t=copy.deepcopy(m)
            t["max_"+kind]=t["used_"+kind]
            p=evaluate_autonomous(t,self.policy,self.facts,now=self.now)
            self.assertEqual((p["outcome"],p["reason"]),("stop","budget_exhausted"))

    def test_busy_or_unavailable_runtime(self):
        self.complete()
        self.assertEqual(self.preview(AdmissionFacts(True,True,{"status":"running"}))["reason"],"executor_busy")
        self.assertEqual(self.preview(AdmissionFacts(False,False,None))["reason"],"executor_unavailable")

    def test_expiry_and_revocation(self):
        m=self.complete()
        self.now=m["expires_at"]
        self.assertEqual(self.preview()["reason"],"grant_not_live")
        self.assertEqual(self.store.latest(self.policy)["status"],"expired")
        self.assertIsNone(self.store.renew(self.mid,60,owner_user_id=10,message_id=3,policy=self.policy))
        self.assertTrue(self.store.revoke(self.mid,owner_user_id=10,policy=self.policy))
        self.assertEqual(self.preview()["reason"],"grant_not_live")

    def test_generation_fence(self):
        self.complete()
        p=replace(self.policy,generation=1)
        self.assertEqual(self.preview(policy=p)["reason"],"grant_not_live")
        self.assertEqual(self.store.latest(p)["status"],"invalidated")

    def test_unverified_checkpoint_not_eligible(self):
        self.complete(verified=False)
        self.assertEqual(self.preview()["reason"],"checkpoint_not_ready_or_unverified")

    def test_history_tamper_fails_closed(self):
        m=self.complete()
        for key,value in (("event_id","f"*32),("base_sha","f"*40),("task_no",2),
                          ("branch","main"),("worker_attempts",[]),("proposal_sha256","f"*64)):
            t=copy.deepcopy(m)
            t["task_ledger"][0][key]=value
            self.assertEqual(evaluate_autonomous(t,self.policy,self.facts,now=self.now)["outcome"],"wait",key)
        t=copy.deepcopy(m)
        t["used_tasks"]+=1
        self.assertEqual(evaluate_autonomous(t,self.policy,self.facts,now=self.now)["outcome"],"wait")

    def test_repeated_task_text_not_a_continuation(self):
        self.complete(decision={"action":"propose_task","reason":"repeat","task":"IMPLEMENT   CLI"})
        self.assertEqual(self.preview()["reason"],"identical_previous_task")

    def test_host_command_creates_only_authorized_grant(self):
        h=Mock()
        h.bot_id=5
        h.bot_username="RagnaBot"
        h.config.chat_id=-123
        h.config.allowed_user_ids=frozenset({10,11})
        h.config.mission_allowed_user_ids=frozenset({10})
        h.config.peers=frozenset()
        h.config.peer_bot_ids=frozenset()
        h.config.mission_execution_enabled=True
        h.config.mission_cognition_enabled=True
        h.config.action_mode="execute"
        h.missions=self.store
        h.control=ControlState(str(self.root/"control.json"))
        h._mission_policy.return_value=self.policy
        h._continuation_facts.return_value=self.facts
        msg={"chat":{"id":-123,"type":"supergroup"},"message_id":1,
             "from":{"id":10,"is_bot":False},
             "text":"/mission@RagnaBot start-autonomous demo 60 10 5 15 | CLI | tests pass"}
        self.assertTrue(AgentRelay._handle_mission_command(h,msg))
        m=self.store.latest(self.policy)
        self.assertEqual(m["autonomous_grant"],AUTONOMOUS_GRANT)
        self.assertEqual(m["cognition"]["state"],"ready")
        self.assertEqual(m["used_tasks"],0)
        self.assertTrue(AgentRelay._handle_mission_command(h,dict(msg,message_id=2,text="/mission@RagnaBot autonomous-preview")))
        self.assertIn("initial_task_not_returned",h.api.call.call_args.args[1]["text"])
        h._background.run.assert_not_called()
        h.mission_cognition.turn.assert_not_called()
        h.work.start.assert_not_called()
