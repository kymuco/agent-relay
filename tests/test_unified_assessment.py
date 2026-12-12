"""AR3c: one evidence-based assessment in the protected independent agency lane.

Actual Host receipt and mission journals, controlled provider/Git observations.
No external model calls or repository mutations.
"""
import json
from contextlib import closing
from dataclasses import replace
from threading import Event, Lock
from types import SimpleNamespace
from unittest import TestCase

from agent_relay import AgentRelay
from gateway_cwa import GatewayCwaTransport
from gateway_cognition import GatewayCognition
from mission_remote_goal_state import RemoteGoal
from mission_remote_goal import candidate_for_request
from mission_state import MissionStore
from test_mission_remote_lifecycle import RemoteLifecycleTests
from test_project_gateway_lifecycle import AgencyRemoteLifecycleTests
from test_gateway_cwa import ProtectedCwaTests


class UnifiedAssessmentTests(TestCase):
    defer_review=True
    make_loop=AgencyRemoteLifecycleTests.make_loop

    def setUp(self):
        RemoteLifecycleTests.setUp(self)
        self.assertEqual(self.store.latest(self.policy)["review"]["state"],"ready")
        p=ProtectedCwaTests()
        self.addCleanup(p.doCleanups)
        p.setUp()
        p.journal=self.store.journal
        p.transport=GatewayCwaTransport(p.client,p.journal,p.control)
        self.p=p
        self.cognition=GatewayCognition(p.transport)
        self.lane=RemoteGoal(self.store,scoped_exchange=True)
        self.host=SimpleNamespace(missions=self.store,control=p.control,
            _shutdown=Event(),_native_worker_lock=Lock(),
            _remote_goal_route=lambda:(self.cognition,self.projects),
            _run_permitted=lambda gen:p.control.permits(gen),
            _mission_policy=lambda gen=None:self.policy)

    def claim(self):
        m=self.store.latest(self.policy)
        self.req=self.lane.claim(self.policy,self.projects)
        self.assertIsNotNone(self.req,"verified artifact must be assessable without preliminary review")
        with closing(self.store.journal._connect()) as db:
            eligible=candidate_for_request(db,m,self.policy,self.projects,int(self.store.clock()),self.req)
        self.assertIsNotNone(eligible)
        self.contract=eligible[1]
        self.assertEqual(self.store.latest(self.policy)["used_decisions"],2)
        self.assertIsNone(self.store.claim_review(self.policy,remote_projects=self.projects))
        return self.req

    def assess(self,status="satisfied",**kwargs):
        req=self.claim()
        reply=dict(schema_version=2,criteria=[
            dict(criterion_id=c["criterion_id"],status=status,reason="Controlled assessment",
                 evidence_ids=[] if status=="unknown" else ["RF01","RQ01"])
            for c in self.contract["criteria"]])
        self.host._native_worker_lock.acquire()
        with self.p.send(json.dumps(reply),**kwargs):
            AgentRelay._run_remote_goal(self.host,req,req["generation"])
        self.assertFalse(self.host._native_worker_lock.locked())

    def task(self):
        a=self.f.agency
        return a.f.g.snapshot(a.f.oid,owner=10,policy=self.policy)["tasks"][0]

    def completion(self):
        return self.store.claim_completion(self.policy,idle=True,mode="automatic",
                                           remote_projects=self.projects)

    def test_one_semantic_assessment_then_separate_host_acceptance(self):
        self.assess()
        m=self.store.latest(self.policy)
        self.assertEqual(m["remote_goal"]["state"],"observed")
        self.assertEqual(m["review"]["state"],"ready")
        self.assertEqual(len(self.p.rows()),1)
        self.assertEqual(m["status"],"active")
        self.assertEqual(self.task()["state"],"open")
        req=self.completion()
        self.assertIsNotNone(req)
        result=self.store.finish_completion(req,self.policy,idle=True,head=self.head,
            observed_at=int(self.store.clock()),remote_projects=self.projects)
        self.assertEqual(result["state"],"completed")
        self.assertEqual(self.task()["state"],"accepted")
        self.assertEqual(self.store.latest(self.policy)["used_decisions"],2)

    def test_unknown_remains_unaccepted_and_never_triggers_review(self):
        self.assess("unknown")
        self.assertEqual(self.store.latest(self.policy)["remote_goal"]["state"],"observed")
        self.assertIsNone(self.completion())
        self.assertIsNone(self.store.claim_review(self.policy,remote_projects=self.projects))
        outcome=self.store.settle_agency_mission(self.policy,idle=True)
        self.assertEqual(outcome["reason"],"agency_remote_criteria_not_satisfied")
        self.assertEqual(self.task()["state"],"open")
        a=self.f.agency
        with a.f.k.transaction() as db:
            item=a.f.l._context(db,a.f.oid,10,self.policy)["task_results"]["items"][0]
        self.assertEqual(item["artifact"]["head_sha"],self.head)
        self.assertEqual(item["artifact"]["acceptance"],"not_accepted")

    def test_revoked_before_ack_never_applies_assessment(self):
        def revoke():
            self.policy=replace(self.policy,execution_enabled=False)
        self.assess(before_ack=revoke)
        self.assertEqual(self.p.rows()[0][1:],(None,None))
        self.assertNotEqual(self.store.latest(self.policy)["remote_goal"]["state"],"observed")
        self.assertIsNone(self.completion())

    def test_restart_claim_is_not_replayed_or_replaced_by_review(self):
        self.claim()
        restarted=RemoteGoal(MissionStore(self.store.journal,clock=self.store.clock),
                             scoped_exchange=True)
        self.assertEqual(restarted.recover(),1)
        self.assertIsNone(restarted.claim(self.policy,self.projects))
        self.assertIsNone(self.store.claim_review(self.policy,remote_projects=self.projects))
        self.assertIsNone(self.completion())
        self.assertEqual(self.store.latest(self.policy)["used_decisions"],2)

    def test_selected_scoped_lane_defers_review_before_claim(self):
        self.assertIsNone(self.store.claim_review(self.policy,remote_projects=self.projects,
                                                  scoped_remote_goal=True))
        self.assertEqual(self.store.latest(self.policy)["used_decisions"],1)
        self.claim()
        self.assertIsNone(self.store.claim_review(self.policy))

    def test_unscoped_review_can_still_be_claimed_before_direct_attempt(self):
        review=self.store.claim_review(self.policy,remote_projects=self.projects)
        self.assertIsNotNone(review)
        self.assertIsNone(self.lane.claim(self.policy,self.projects))

    def test_legacy_unreviewed_route_still_requires_review(self):
        self.assertIsNone(RemoteGoal(self.store).claim(self.policy,self.projects))

    def test_missing_acquisition_cannot_enter_unified_assessment(self):
        with self.f.agency.f.k.transaction(write=True) as db:
            db.execute("DELETE FROM mission_remote_evidence WHERE mission_id=?",(self.mid,))
        self.assertIsNone(self.lane.claim(self.policy,self.projects))
