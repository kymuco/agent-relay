"""PA-01c: actual agency, worker, operation, evidence and completion journals.

Only model replies and remote observations use controlled fixtures. No real
GitHub mutation, CI invocation or source execution. The production capability
projection remains empty until the Host activation slice.
"""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from agent_control import ControlState
from gateway_ledger import GatewayLedger
from mission_admission import AdmissionFacts
from mission_gateway import MissionGateway
import test_project_gateway_admission as agency_fixture
import test_mission_gateway_loop as loop_fixture
import test_mission_remote_lifecycle as lifecycle_fixture


class AgencyLoopFixture(TestCase):
    run_loop=loop_fixture.DeveloperLoopTests.run_loop

    def make_mission(self):
        a=agency_fixture.RemoteAgencyTests()
        self.addCleanup(a.doCleanups)
        a.setUp()
        a.start()
        a.tick()
        self.agency=a
        store=a.f.m
        policy=a.f.p
        mid=store.latest(policy)["mission_id"]
        self.assertIsNotNone(store.claim_cognition(policy))
        store.finish_cognition(mid,policy,decision=dict(action="propose_task",reason="Fixture",task="Work a"))
        m=store.reserve_dispatch(policy,AdmissionFacts(True,False,{"status":"idle","id":0}))
        self.assertIsNotNone(m)
        self.assertTrue(store.bind_dispatch(mid,m["dispatch"]["branch"],42))
        self.assertTrue(store.pin_initial_base(mid,42,policy,base_ref="refs/heads/main",
                                              base_sha="a"*40,base_tree="b"*40))
        control=ControlState(str(a.f.j.path.parent/"control.json"))
        ledger=GatewayLedger(a.f.j,control)
        bridge=MissionGateway(store,ledger,agency_enabled=True,
            local_guard=lambda *args: self.fail("shared guard used for agency"),
            remote_guard=lambda *args: self.fail("shared remote guard used for agency"))
        return SimpleNamespace(store=store,policy=policy,bridge=bridge,ledger=ledger,
            host=SimpleNamespace(control=control),claim=lambda **kw:bridge.claim(mid,42,99,policy,**kw))

    def setUp(self):
        loop_fixture.DeveloperLoopTests.setUp(self)
        self.assertIsNotNone(self.b)
        def root(repository,repository_id,base,base_tree,*,permitted):
            self.assertTrue(permitted())
            return dict(repository=repository,repository_id=repository_id,base=base,
                base_tree=base_tree,repository_node_id="R_fixture",ref_node_id="REF_main",
                root_observed=True,execution_authorized=False)
        self.adapter.project_root.side_effect=root


class AgencyGatewayTests(TestCase):
    def setUp(self):
        self.f=AgencyLoopFixture()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def test_c01_exact_child_reuses_existing_protected_loop(self):
        r=self.f.run_loop(Mock(side_effect=[
            '{"action":"read_file","path":"a.py"}',
            '{"action":"commit_files","edits":[{"path":"a.py","mode":"replace","text":"new"}]}']))
        self.assertEqual(r.state,"commit_observed")
        self.assertEqual([x.operation for x in self.f.calls],["read_file","create_branch","commit_files"])
        self.assertEqual(self.f.adapter.project_root.call_count,2)
        self.assertIsNone(self.f.run_loop(Mock()))
        self.assertFalse(r.execution_verified)

    def test_c02_moved_root_denies_mutation_submission(self):
        self.f.adapter.project_root.side_effect=None
        self.f.adapter.project_root.return_value=None
        r=self.f.run_loop(lambda _:'{"action":"commit_files","edits":[{"path":"a.py","mode":"create","text":"new"}]}')
        self.assertNotEqual(r.state,"commit_observed")
        self.assertEqual(self.f.adapter.project_root.call_count,1)
        history=self.f.f.ledger.status(self.f.b.mission_id)
        self.assertFalse(any(x["state"] in ("observed","submitted","uncertain") for x in history))
        self.assertEqual(self.f.adapter.execute.call_count,1)

    def test_c03_revoke_during_root_read_denies_mutation(self):
        a=self.f.agency
        old=self.f.adapter.project_root.side_effect
        def revoke(*args,**kw):
            obs=old(*args,**kw)
            a.f.a.revoke(a.f.gid,owner=10,policy=a.f.p,message_id=14)
            return obs
        self.f.adapter.project_root.side_effect=revoke
        r=self.f.run_loop(lambda _:'{"action":"commit_files","edits":[{"path":"a.py","mode":"create","text":"new"}]}')
        self.assertNotEqual(r.state,"commit_observed")
        self.assertFalse(any(x["state"]=="observed" for x in self.f.f.ledger.status(self.f.b.mission_id)))


class AgencyRemoteLifecycleTests(TestCase):
    setUp=lifecycle_fixture.RemoteLifecycleTests.setUp
    claim=lifecycle_fixture.RemoteLifecycleTests.claim

    def make_loop(self):
        f=AgencyLoopFixture()
        self.addCleanup(f.doCleanups)
        f.setUp()
        return f

    def test_c04_remote_completion_atomically_accepts_exact_task(self):
        req=self.claim()
        result=self.store.finish_completion(req,self.policy,idle=True,head=self.head,
            observed_at=int(self.store.clock()),remote_projects=self.projects)
        self.assertEqual(result["state"],"completed")
        m=self.store.latest(self.policy)
        self.assertEqual(m["status"],"completed")
        self.assertEqual(m["completion"]["completion_kind"],"host_admitted_remote_model_assessment")
        a=self.f.agency
        graph=a.f.g.snapshot(a.f.oid,owner=10,policy=self.policy)
        t=next(x for x in graph["tasks"] if x["key"]=="a")
        self.assertEqual(t["state"],"accepted")
        self.assertEqual(t["acceptance"]["completion_sha256"],result["completion_sha256"])
        self.assertEqual(t["acceptance"]["head_sha"],self.head)
        self.assertEqual(t["acceptance"]["evidence_kind"],"remote_workflow_status_only")
        self.assertFalse(t["acceptance"]["semantic_certification"])
        self.assertEqual(a.f.used(),1)
        with a.f.k.transaction() as db:
            ctx=a.f.l._context(db,a.f.oid,10,self.policy)
        item=ctx["task_results"]["items"][0]
        self.assertEqual(item["assessment"]["source"],"historical_remote_model_assessment")
        self.assertEqual(item["remote_result"]["head_sha"],self.head)
        self.assertFalse(item["remote_result"]["integrated_into_base"])
        self.assertIsNone(a.tick())

    def test_c05_wrong_head_does_not_accept_task(self):
        req=self.claim()
        result=self.store.finish_completion(req,self.policy,idle=True,head="9"*40,
            observed_at=int(self.store.clock()),remote_projects=self.projects)
        self.assertEqual(result["state"],"blocked")
        a=self.f.agency
        self.assertEqual(a.f.g.snapshot(a.f.oid,owner=10,policy=self.policy)["tasks"][0]["state"],"open")

    def test_c06_revoked_parent_blocks_remote_completion(self):
        req=self.claim()
        a=self.f.agency
        a.f.a.revoke(a.f.gid,owner=10,policy=self.policy,message_id=14)
        self.assertFalse(self.store.completion_claim_live(req,self.policy,idle=True,remote_projects=self.projects))
        self.store.finish_completion(req,self.policy,idle=True,head=self.head,
            observed_at=int(self.store.clock()),remote_projects=self.projects)
        self.assertNotEqual(self.store.latest(self.policy)["status"],"completed")
        self.assertEqual(a.f.g.snapshot(a.f.oid,owner=10,policy=self.policy)["tasks"][0]["state"],"open")
