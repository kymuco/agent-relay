"""NA-09.6d2: explicit parent authority, conclusive stop and no task acceptance."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch
import test_project_agency_admission as fixture
from project_agency_settlement import SETTLEMENT_POLICY,stopped_reason
from mission_finish import AUTO_COMPLETION
from mission_auto_evidence import AUTO_EVIDENCE


class SettlementTests(TestCase):
    def setUp(self):
        self.f=fixture.AtomicAgencyTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def new_grant(self):
        self.f.a.revoke(self.f.gid,owner=10,policy=self.f.p,message_id=10)
        self.f.p=replace(self.f.p,agency_evidence_projects=frozenset({"demo"}))
        self.f.gid=self.f.a.start(self.f.oid,10,0,1,owner=10,policy=self.f.p,message_id=11)

    def state(self):
        return self.f.g.snapshot(self.f.oid,owner=10,policy=self.f.p)["tasks"][0]["state"]

    def settle(self,idle=True):
        return self.f.m.settle_agency_mission(self.f.p,idle=idle)

    def initial_stop(self):
        c=self.f.m.claim_cognition(self.f.p)
        self.assertIsNotNone(c)
        with self.f.k.transaction(write=True) as db:
            db.execute("""UPDATE mission_cognition SET state='observed',decision_body=?
                WHERE mission_id=?""",('{"action":"wait","task":"","reason":"Fixture"}',c["mission_id"]))

    def test_s01_new_grant_records_exact_automatic_authority(self):
        self.new_grant()
        m=self.f.admit()
        self.assertEqual(m["agency_origin"]["settlement_policy"],SETTLEMENT_POLICY)
        self.assertEqual(m["completion_policy"],AUTO_COMPLETION)
        self.assertEqual(m["evidence_policy"],AUTO_EVIDENCE)
        self.assertNotIn("semantic_repair_policy",m)
        self.assertEqual(self.f.m.latest(self.f.p)["status"],"active")
        self.assertIsNone(self.settle())

    def test_s02_old_grant_does_not_acquire_new_authority(self):
        self.f.p=replace(self.f.p,agency_evidence_projects=frozenset({"demo"}))
        m=self.f.admit()
        self.assertNotIn("settlement_policy",m["agency_origin"])
        self.assertNotIn("completion_policy",m)
        self.initial_stop()
        self.assertIsNone(self.settle())
        self.assertEqual(self.f.m.latest(self.f.p)["status"],"active")

    def test_s03_initial_stop_releases_slot_without_acceptance(self):
        self.new_grant()
        m=self.f.admit()
        self.initial_stop()
        self.assertIsNone(self.settle(idle=False))
        out=self.settle()
        self.assertEqual(out["reason"],"agency_settled_initial_stop")
        self.assertEqual(self.f.m.latest(self.f.p)["status"],"invalidated")
        self.assertEqual(self.state(),"open")
        self.assertEqual(self.f.used(),1)
        self.assertIsNone(self.settle())
        self.assertEqual(self.f.m.latest(self.f.p)["mission_id"],m["mission_id"])

    def test_s04_disabled_policy_fences_child(self):
        self.new_grant()
        self.f.admit()
        p=replace(self.f.p,agency_evidence_projects=frozenset())
        self.assertEqual(self.f.m.latest(p)["end_reason"],"agency_settlement_disabled")
        self.assertEqual(self.state(),"open")

    def test_s05_claimed_or_pending_not_settled(self):
        self.new_grant()
        self.f.admit()
        self.f.m.claim_cognition(self.f.p)
        self.assertIsNone(self.settle())
        self.assertEqual(self.f.m.latest(self.f.p)["status"],"active")

    def test_s06_partial_assessment_and_completion_block(self):
        self.new_grant()
        m=self.f.admit()
        # Synthetic projection only: no execution or real observations claimed.
        m.update(dispatch=dict(state="returned"),work_result=dict(event_id="fixture"),
            cognition=dict(state="observed"),review=dict(state="observed",decision=dict(action="propose_finish")),
            goal_evaluation=dict(state="observed",evaluation=dict(all_satisfied=False)))
        self.assertEqual(stopped_reason(m,self.f.p,self.f.now),"agency_settled_criteria_not_satisfied")
        m["goal_evaluation"]["evaluation"]["all_satisfied"]=True
        m["completion_attempt"]=dict(state="claimed")
        self.assertIsNone(stopped_reason(m,self.f.p,self.f.now))
        m["completion_attempt"]["state"]="blocked"
        self.assertEqual(stopped_reason(m,self.f.p,self.f.now),"agency_settled_completion_unavailable")

    def test_s07_review_next_task_and_pending_observation(self):
        self.new_grant()
        m=self.f.admit()
        m.update(dispatch=dict(state="returned"),work_result=dict(event_id="fixture"),
            cognition=dict(state="observed"),review=dict(state="observed",decision=dict(action="propose_task")),
            used_tasks=1,used_worker_turns=1)
        self.assertEqual(stopped_reason(m,self.f.p,self.f.now),"agency_settled_child_budget")
        m["regression_evidence"]=[dict(state="claimed")]
        self.assertIsNone(stopped_reason(m,self.f.p,self.f.now))

    def test_s08_unavailable_evidence_is_not_completion(self):
        self.new_grant()
        m=self.f.admit()
        m.update(dispatch=dict(state="returned"),work_result=dict(event_id="fixture"),
            cognition=dict(state="observed"),review=dict(state="observed",decision=dict(action="propose_finish")))
        with patch("project_agency_settlement.next_lane",return_value=(None,"test_attempt_not_passed")):
            self.assertEqual(stopped_reason(m,self.f.p,self.f.now),"agency_settled_test_attempt_not_passed")
        with patch("project_agency_settlement.next_lane",return_value=("test","eligible")):
            self.assertIsNone(stopped_reason(m,self.f.p,self.f.now))
