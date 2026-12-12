"""AR3c: one evidence-based assessment in the protected independent agency lane.

Actual Host receipt and mission journals, controlled provider/Git observations.
No external model calls or repository mutations.
"""
import json
from contextlib import closing
from dataclasses import replace
from threading import Event, Lock
from types import MethodType, SimpleNamespace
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

    def assess(self,status="satisfied",*,evidence_ids=None,**kwargs):
        req=self.claim()
        reply=dict(schema_version=2,criteria=[
            dict(criterion_id=c["criterion_id"],status=status,reason="Controlled assessment",
                 evidence_ids=(evidence_ids if evidence_ids is not None else
                               [] if status=="unknown" else ["RF01","RQ01"]))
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

    def test_production_ticks_select_direct_assessment_without_preliminary_review(self):
        # Real production dispatch methods and route selection. Only the
        # provider, work-idle boundary and thread scheduling are controlled.
        h=self.host
        h._gateway_cwa_blocked=True
        h._gateway_cognition=self.cognition
        h._gateway_runtime=SimpleNamespace(propose=self.p.transport)
        h.mission_cognition=SimpleNamespace(stateless=self.cognition.mission_text)
        h.config=SimpleNamespace(mission_execution_enabled=True,action_mode="execute",
                                 work_executor="github")
        h.work=SimpleNamespace(admission_snapshot=lambda:dict(status="completed"))
        h._mission_thread=None
        h._remote_evidence_projects=lambda:self.projects
        h._remote_goal_route=MethodType(AgentRelay._remote_goal_route,h)
        h._run_remote_goal=MethodType(AgentRelay._run_remote_goal,h)
        h._tick_remote_goal=MethodType(AgentRelay._tick_remote_goal,h)
        def forbidden_review(*args):
            self.fail("preliminary review must not be dispatched")
        h._run_mission_review=forbidden_review
        launched=[]
        def launch(thread):
            launched.append(thread.name)
            thread.run()
        h._start_managed_thread=launch
        self.assertEqual(h._remote_goal_route(),(self.cognition,self.projects))
        m=self.store.latest(self.policy)
        reply=dict(schema_version=2,criteria=[
            dict(criterion_id=f"C{i:02d}",status="satisfied",
                 reason="Controlled scheduler assessment",evidence_ids=["RF01","RQ01"])
            for i in range(1,len(m["criteria"])+1)])
        with self.p.send(json.dumps(reply)):
            # Same relative ordering as the AgentRelay main loop.
            AgentRelay._tick_mission_review(h)
            self.assertEqual(launched,[])
            self.assertEqual(self.store.latest(self.policy)["used_decisions"],1)
            AgentRelay._tick_goal_evaluation(h)
            AgentRelay._tick_mission_review(h)
            AgentRelay._tick_goal_evaluation(h)
        self.assertEqual(launched,["AgentRelayRemoteGoal"])
        self.assertEqual(len(self.p.rows()),1)
        self.assertEqual(self.store.latest(self.policy)["used_decisions"],2)
        self.assertEqual(self.store.latest(self.policy)["review"]["state"],"ready")
        self.assertEqual(self.store.latest(self.policy)["remote_goal"]["state"],"observed")
        self.assertIsNotNone(self.completion())

    def test_unsatisfied_after_green_ci_is_not_accepted(self):
        # This fixture's CI observation is passed; it is not semantic proof.
        self.assess("unsatisfied")
        self.assertIsNone(self.completion())
        self.assertIsNone(self.lane.claim(self.policy,self.projects))
        self.assertIsNone(self.store.claim_review(self.policy))
        stopped=self.store.settle_agency_mission(self.policy,idle=True)
        self.assertEqual(stopped["reason"],"agency_remote_criteria_not_satisfied")
        self.assertEqual(self.task()["state"],"open")

    def test_partial_after_green_ci_is_not_accepted_or_retried(self):
        self.assess("partial")
        self.assertIsNone(self.completion())
        self.assertIsNone(self.lane.claim(self.policy,self.projects))
        self.assertIsNone(self.store.claim_review(self.policy))
        self.assertEqual(self.store.settle_agency_mission(self.policy,idle=True)["reason"],
                         "agency_remote_criteria_not_satisfied")

    def test_foreign_evidence_reference_fails_without_review_fallback(self):
        self.assess(evidence_ids=["RF99"])
        goal=self.store.latest(self.policy)["remote_goal"]
        self.assertEqual((goal["state"],goal["reason"]),("failed","evidence_identity"))
        self.assertIsNone(self.completion())
        self.assertIsNone(self.lane.claim(self.policy,self.projects))
        self.assertIsNone(self.store.claim_review(self.policy))
        self.assertEqual(self.store.settle_agency_mission(self.policy,idle=True)["reason"],
                         "agency_remote_assessment_unavailable")
        self.assertEqual(self.task()["state"],"open")

    def test_revocation_after_ack_cannot_apply_assessment(self):
        def revoke():
            self.policy=replace(self.policy,execution_enabled=False)
        self.assess(after_ack=revoke)
        self.assertIsNotNone(self.p.rows()[0][1])
        self.assertNotEqual(self.store.latest(self.policy)["remote_goal"]["state"],"observed")
        self.assertIsNone(self.completion())
        self.assertEqual(self.task()["state"],"open")

    def test_changed_head_blocks_acceptance_after_direct_assessment(self):
        self.assess()
        req=self.completion()
        self.assertIsNotNone(req)
        outcome=self.store.finish_completion(req,self.policy,idle=True,head="9"*40,
            observed_at=int(self.store.clock()),remote_projects=self.projects)
        self.assertEqual(outcome,dict(state="blocked",reason="remote_head_mismatch"))
        self.assertEqual(self.task()["state"],"open")
        self.assertIsNone(self.completion())
        self.assertIsNone(self.store.claim_review(self.policy))
        self.assertEqual(self.store.settle_agency_mission(self.policy,idle=True)["reason"],
                         "agency_remote_completion_unavailable")

    def test_deleted_acquisition_after_claim_prevents_dispatch(self):
        req=self.claim()
        with self.f.agency.f.k.transaction(write=True) as db:
            db.execute("DELETE FROM mission_remote_evidence WHERE mission_id=?",(self.mid,))
        self.assertIsNone(self.lane.prompt_for(req,self.policy,self.projects))
        self.assertEqual(self.p.rows(),[])
        self.assertTrue(self.lane.finish(req,self.policy,self.projects,permitted=True))
        self.assertEqual(self.store.latest(self.policy)["remote_goal"]["state"],"discarded")
        self.assertIsNone(self.completion())
        self.assertIsNone(self.store.claim_review(self.policy))
