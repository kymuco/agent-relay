"""PA-01b: real journal admission and fixed-query root observation.

No actual network or external effects. The Host capability projection remains
empty in production until PA-01c wires the protected worker and settlement.
"""
from copy import deepcopy
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock,patch

from agent_control import ControlState
from gateway_ledger import GatewayLedger
from github_gateway_read import GitHubReadAdapter,SCOPE
from mission_admission import AdmissionFacts
from mission_gateway import MissionGateway
from project_agency import authority_valid
from project_agency_runtime import ActivityRuntime
from project_gateway_scope import REMOTE_SETTLEMENT_POLICY
import test_project_gateway_scope as fixture


class RemoteAgencyTests(TestCase):
    def setUp(self):
        self.f=fixture.GatewayScopeTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.sha=self.f.register()
        self.f.set_paths(["a.py"])
        self.f.a.revoke(self.f.gid,owner=10,policy=self.f.p,message_id=12)
        self.f.p=replace(self.f.p,agency_runtime_enabled=True,
                         agency_gateway_projects=frozenset({("demo","owner/repo",99)}))
        self.runtime=ActivityRuntime(self.f.d,self.f.ad)

    def start(self,*,policy=None,sha=None,plans=0,missions=2):
        self.f.gid=self.f.a.start(self.f.oid,10,plans,missions,owner=10,
            policy=policy or self.f.p,message_id=13,automatic=True,
            gateway_scope_sha256=self.sha if sha is None else sha)
        return self.f.gid

    def tick(self,policy=None):
        return self.runtime.tick(policy or self.f.p,plan_idle=True,mission_idle=True)

    def test_b01_remote_parent_requires_explicit_scope_and_capability(self):
        for p,sha in ((replace(self.f.p,agency_gateway_projects=frozenset()),self.sha),
                      (replace(self.f.p,agency_gateway_projects=frozenset({("demo","owner/repo",100)})),self.sha),
                      (self.f.p,"e"*64)):
            with self.subTest(p=p,sha=sha),self.assertRaisesRegex(ValueError,"agency_gateway_route_unavailable"):
                self.start(policy=p,sha=sha)
        gid=self.start()
        g=self.f.show()["contract"]
        v=self.f.a.show(gid,owner=10,policy=self.f.p)
        parent=v["grant"]
        self.assertEqual(parent["gateway_scope_sha256"],self.sha)
        self.assertEqual(g["scope"]["repository_id"],99)
        self.assertEqual(parent["settlement_policy"],REMOTE_SETTLEMENT_POLICY)
        self.assertEqual(parent["authority_contract"]["effects"],["mission.create_gateway_isolated"])
        self.assertTrue(authority_valid(parent))
        for change in ({"authority_contract":None},{"gateway_scope_sha256":"f"*64},
                       {"settlement_policy":None}):
            self.assertFalse(authority_valid({**parent,**change}))
        self.assertIsNone(self.f.m.latest(self.f.p))

    def test_b02_scheduler_atomically_creates_exact_child_once(self):
        gid=self.start()
        c=self.f.candidate()
        self.assertEqual(c["gateway_contract"]["paths"],["a.py"])
        self.assertEqual(c["gateway_contract"]["base"],self.f.scope()["base"])
        out=self.tick()
        self.assertEqual(out["kind"],"mission")
        self.assertEqual(out["grant_id"],gid)
        self.assertFalse(out["execution_observed"])
        m=self.f.m.latest(self.f.p)
        self.assertEqual(m["mission_id"],out["operation_id"])
        self.assertEqual(m["agency_origin"]["gateway_contract"],c["gateway_contract"])
        self.assertEqual(m["agency_origin"]["grant_id"],gid)
        self.assertEqual(m["used_worker_turns"],0)
        self.assertFalse(m["merge_allowed"])
        self.assertEqual(self.f.used(),1)
        self.assertIsNone(self.tick())
        with self.f.k.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM project_task_mission_bindings").fetchone(),(1,))
            self.assertEqual(db.execute("SELECT count(*) FROM project_mission_links").fetchone(),(1,))

    def test_b03_failed_child_creation_rolls_back_debit(self):
        self.start()
        with patch.object(self.f.m,"create",side_effect=RuntimeError("fixture")):
            with self.assertRaisesRegex(RuntimeError,"fixture"):
                self.tick()
        self.assertEqual(self.f.used(),0)
        self.assertIsNone(self.f.m.latest(self.f.p))
        self.assertIsNotNone(self.tick())

    def test_b04_revoke_and_changed_route_fence_existing_child(self):
        self.start()
        self.tick()
        mid=self.f.m.latest(self.f.p)["mission_id"]
        p=replace(self.f.p,agency_gateway_projects=frozenset())
        m=self.f.m.latest(p)
        self.assertEqual(m["status"],"invalidated")
        self.assertEqual(m["end_reason"],"agency_gateway_route_unavailable")
        self.assertIsNone(self.tick(p))
        self.assertEqual(self.f.m.latest(self.f.p)["status"],"invalidated")
        self.assertFalse(self.f.m.begin_worker_turn(mid,42,self.f.p))

    def test_b05_revocation_and_exact_task_contract(self):
        self.start()
        self.tick()
        self.f.a.revoke(self.f.gid,owner=10,policy=self.f.p,message_id=14)
        self.assertEqual(self.f.m.latest(self.f.p)["end_reason"],"agency_parent_revoked")
        self.assertIsNone(self.tick())
        self.assertEqual(self.f.used(),1)

    def test_b06_outside_path_or_stale_context_never_debits(self):
        self.start()
        c=self.f.candidate()
        self.f.set_paths(["other.py"],msg=14,rev=2)
        self.assertIsNone(self.tick())
        with self.assertRaisesRegex(ValueError,"agency_candidate_stale"):
            self.f.admit(c)
        self.assertEqual(self.f.used(),0)
        self.assertIsNone(self.f.m.latest(self.f.p))

    def test_b07_exact_root_pin_and_legacy_worker_deny(self):
        self.start()
        self.tick()
        store=self.f.m
        p=self.f.p
        mid=store.latest(p)["mission_id"]
        self.assertIsNotNone(store.claim_cognition(p))
        store.finish_cognition(mid,p,decision=dict(action="propose_task",reason="Fixture",task="Work a"))
        m=store.reserve_dispatch(p,AdmissionFacts(True,False,{"status":"idle","id":0}))
        self.assertIsNotNone(m)
        self.assertTrue(store.bind_dispatch(mid,m["dispatch"]["branch"],42))
        for base_ref,base_sha,base_tree in (("refs/heads/other","a"*40,"b"*40),
                                           ("refs/heads/main","c"*40,"b"*40),
                                           ("refs/heads/main","a"*40,"c"*40)):
            self.assertFalse(store.pin_initial_base(mid,42,p,base_ref=base_ref,
                                                   base_sha=base_sha,base_tree=base_tree))
        self.assertTrue(store.pin_initial_base(mid,42,p,base_ref="refs/heads/main",
                                              base_sha="a"*40,base_tree="b"*40))
        self.assertFalse(store.begin_worker_turn(mid,42,p))
        control=ControlState(str(self.f.j.path.parent/"control.json"))
        bridge=MissionGateway(store,GatewayLedger(self.f.j,control))
        # The live protected binding remains disabled until PA-01c.
        self.assertIsNone(bridge.claim(mid,42,99,p,enabled=True))
        with self.f.k.transaction() as db:
            self.assertEqual(db.execute("SELECT state FROM mission_worker_turns WHERE mission_id=?",
                                        (mid,)).fetchone(),("reserved",))


class RootObservationTests(TestCase):
    def setUp(self):
        self.adapter=GitHubReadAdapter("fixture-token-with-no-credentials")
        self.base=dict(ref="refs/heads/main",sha="a"*40)
        obj=dict(__typename="Commit",oid="a"*40,tree={"oid":"b"*40})
        self.repo=dict(id="R_fixture",databaseId=99,nameWithOwner="owner/repo",
            defaultBranchRef={"name":"main"},base=deepcopy(obj),
            ref=dict(id="REF_main",name="main",prefix="refs/heads/",target=deepcopy(obj)))
        self.adapter._query=Mock(return_value={"repository":self.repo})

    def read(self,permitted=lambda:True):
        return self.adapter.project_root("owner/repo",99,self.base,"b"*40,permitted=permitted)

    def test_b08_exact_read_is_not_authority(self):
        r=self.read()
        self.assertTrue(r["root_observed"])
        self.assertFalse(r["execution_authorized"])
        self.assertEqual(r["base"],self.base)
        self.adapter._query.assert_called_once_with(SCOPE,dict(owner="owner",name="repo",
            branch="refs/heads/main",base="a"*40))

    def test_b09_moved_missing_wrong_root_or_repository_denied(self):
        original=deepcopy(self.repo)
        for change in ({"databaseId":100},{"nameWithOwner":"owner/other"},{"ref":None},
                       {"ref":{**original["ref"],"target":{**original["base"],"oid":"c"*40}}},
                       {"base":{**original["base"],"tree":{"oid":"c"*40}}}):
            with self.subTest(change=change):
                self.adapter._query.return_value={"repository":{**original,**change}}
                self.assertIsNone(self.read())

    def test_b10_stop_before_or_after_query_denies(self):
        self.assertIsNone(self.read(lambda:False))
        self.adapter._query.assert_not_called()
        self.assertIsNone(self.read(Mock(side_effect=[True,False])))
        self.adapter._query.assert_called_once()
