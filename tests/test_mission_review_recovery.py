import copy
import json
import unittest
from contextlib import closing
from dataclasses import replace

from mission_accumulated import accumulated_checkpoint
from mission_autonomous import native_admissions_valid
from mission_cognition import parse_decision,CognitionFailure
from mission_review_recovery import AUTO_REVIEW_RETRY
from mission_state import MissionStore
import test_mission_autonomous_loop as fixture


class AccumulatedRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.AutonomousLoopTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store,self.policy=self.f.store,self.f.policy

    def enable_fixture(self,mid,automatic=False):
        # Synthetic original grant opt-in; production never edits an old grant.
        with closing(self.store.journal._connect()) as db,db:
            raw=db.execute("SELECT grant_body FROM missions WHERE mission_id=?",(mid,)).fetchone()[0]
            g=json.loads(raw)
            g["format_recovery"]=True
            if automatic:
                g["accumulated_retry_policy"]=dict(AUTO_REVIEW_RETRY)
            db.execute("UPDATE missions SET grant_body=? WHERE mission_id=?",(json.dumps(g),mid))

    def fail_native(self,automatic=False,reason="format_task"):
        m=self.f.second_reviewed()
        self.enable_fixture(m["mission_id"],automatic)
        self.f.complete_native("1"*40,"2"*40)
        m=self.store.claim_native_review(self.policy)
        self.assertIsNotNone(m)
        t=m["task_ledger"][-1]
        self.assertTrue(self.store.finish_native_review(m["mission_id"],3,t["event_id"],
            self.policy,reason=reason))
        return self.store.latest(self.policy)

    def arm(self,m,no=3,msg=98701,owner=None):
        return self.store.arm_accumulated_retry(m["mission_id"],no,
            owner_user_id=m["owner_user_id"] if owner is None else owner,message_id=msg,policy=self.policy)

    def finish(self,m,decision=fixture.FOURTH,reason="turn_failed"):
        t=m["task_ledger"][-1]
        return self.store.finish_native_review(m["mission_id"],t["task_no"],t["event_id"],
            self.policy,decision=decision,reason=reason,retry_id=t["review"]["recovery"]["retry_id"])

    def test_native_legacy_retry_continues_exact_chain(self):
        first=self.fail_native()
        self.assertIsNone(self.store.claim_native_review(self.policy))
        self.assertFalse(self.arm(first,owner=-1))
        self.assertFalse(self.arm(first,no=2))
        self.assertTrue(self.arm(first))
        ready=self.store.latest(self.policy)
        self.assertEqual(ready["used_decisions"],first["used_decisions"])
        self.assertEqual(ready["task_ledger"][-1]["review"]["recovery"]["original"],
                         first["task_ledger"][-1]["review"])
        m=self.store.claim_native_review(self.policy)
        self.assertEqual(m["used_decisions"],first["used_decisions"]+1)
        self.assertEqual(m["used_tasks"],3)
        self.assertEqual(m["used_worker_turns"],3)
        self.assertEqual(accumulated_checkpoint(m),first["task_ledger"][-1]["review"]["checkpoint"])
        self.assertFalse(self.store.finish_native_review(m["mission_id"],3,m["task_ledger"][-1]["event_id"],
            self.policy,decision=fixture.FOURTH))
        self.assertTrue(self.finish(m))
        observed=self.store.latest(self.policy)
        self.assertEqual(self.store.autonomous_preview(self.policy,self.f.facts)["outcome"],"eligible_preview")
        self.assertFalse(self.arm(observed,msg=98702))
        fourth=self.f.complete_native("3"*40,"4"*40)
        self.assertEqual(fourth["task_ledger"][:3],observed["task_ledger"])
        self.assertTrue(native_admissions_valid(fourth,fourth["task_ledger"]))
        final=self.f.review(fixture.FINISH)
        self.assertEqual(final["used_decisions"],6)
        self.assertEqual(self.store.autonomous_preview(self.policy,self.f.facts)["reason"],"propose_finish")
        reopened=MissionStore(self.store.journal,clock=self.store.clock)
        self.assertEqual(reopened.latest(self.policy),final)

    def test_second_review_retry_then_native_chain(self):
        m=self.f.f.complete()
        self.f.mid=m["mission_id"]
        self.enable_fixture(m["mission_id"])
        m=self.store.claim_accumulated_review(self.policy)
        cp=m["accumulated_review"]["checkpoint"]
        self.assertTrue(self.store.finish_accumulated_review(m["mission_id"],cp["event_id"],self.policy,
            reason="format_task"))
        failed=self.store.latest(self.policy)
        self.assertTrue(self.arm(failed,no=2))
        r=self.store.claim_accumulated_review(self.policy)
        self.assertEqual(r["used_decisions"],failed["used_decisions"]+1)
        self.assertEqual(accumulated_checkpoint(r),cp)
        self.assertTrue(self.store.finish_accumulated_review(r["mission_id"],cp["event_id"],self.policy,
            decision=fixture.THIRD,retry_id=r["accumulated_review"]["recovery"]["retry_id"]))
        self.f.complete_native("1"*40,"2"*40)
        final=self.f.review(fixture.FINISH)
        self.assertEqual(final["used_decisions"],5)
        self.assertEqual(self.store.autonomous_preview(self.policy,self.f.facts)["reason"],"propose_finish")

    def test_automatic_format_retry_once(self):
        first=self.fail_native(automatic=True,reason="task_too_long")
        m=self.store.claim_native_review(self.policy)
        self.assertIsNotNone(m)
        self.assertEqual(m["task_ledger"][-1]["review"]["recovery"]["mode"],"automatic")
        self.assertTrue(self.finish(m,decision=None,reason="task_empty"))
        self.assertIsNone(self.store.claim_native_review(self.policy))
        self.assertFalse(self.arm(self.store.latest(self.policy)))

    def test_no_automatic_transport_retry(self):
        failed=self.fail_native(automatic=True,reason="transport_failed")
        self.assertIsNone(self.store.claim_native_review(self.policy))
        self.assertFalse(self.arm(failed))

    def test_interrupted_retry_does_not_replay(self):
        first=self.fail_native(automatic=True)
        m=self.store.claim_native_review(self.policy)
        self.store.recover_native_tasks()
        after=self.store.latest(self.policy)
        self.assertEqual(after["task_ledger"][-1]["review"]["state"],"interrupted")
        self.assertEqual(after["used_decisions"],m["used_decisions"])
        self.assertIsNone(self.store.claim_native_review(self.policy))
        self.assertFalse(self.finish(m))

    def test_generation_change_fences_retry(self):
        first=self.fail_native()
        self.assertTrue(self.arm(first))
        m=self.store.claim_native_review(self.policy)
        t=m["task_ledger"][-1]
        p=replace(self.policy,generation=self.policy.generation+1)
        self.assertTrue(self.store.finish_native_review(m["mission_id"],3,t["event_id"],p,
            decision=fixture.FOURTH,retry_id=t["review"]["recovery"]["retry_id"]))
        self.assertEqual(self.store.latest(p)["status"],"invalidated")
        self.assertEqual(self.store.latest(p)["task_ledger"][-1]["review"]["state"],"discarded")

    def test_precise_parser_errors_without_relaxation(self):
        for action,task,code in (("propose_task","x"*1601,"task_too_long"),
                ("propose_task","","task_empty"),("propose_task",None,"task_invalid_type"),
                ("propose_finish","x","task_unexpected")):
            raw=json.dumps(dict(action=action,reason="fixture",task=task))
            with self.assertRaises(CognitionFailure) as err:
                parse_decision(raw,detailed=True)
            self.assertEqual(err.exception.code,code)
            with self.assertRaises(CognitionFailure) as legacy:
                parse_decision(raw)
            self.assertEqual(legacy.exception.code,"format_task")
