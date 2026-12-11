"""New root, same protected route: controlled local journal tests."""
from copy import deepcopy
from dataclasses import replace
from unittest import TestCase

from github_gateway_read import oid as blob_oid
from project_gateway_scope import ProjectGatewayScope, digest
from project_kernel import canonical
import test_project_gateway_admission as fixture
from test_project_gateway_planning import op


class ObjectiveScopeTests(TestCase):
    def setUp(self):
        self.a=fixture.RemoteAgencyTests()
        self.addCleanup(self.a.doCleanups)
        self.a.setUp()
        self.f=self.a.f
        self.old=self.f.show()
        self.store=ProjectGatewayScope(self.f.k)
        self.oid=self.objective(20)
        self.data=dict(repository_id=99,base=dict(ref="refs/heads/fixture/next",sha="c"*40),
                       base_tree="d"*40,paths=["new_a.py","new_b.py"])
        self.p=self.f.p

    def objective(self,msg):
        return self.f.k.objective(self.f.pid,"Correct documented defects",["Pass"],
                                  owner=10,policy=self.f.p,message_id=msg)

    def register(self,*,oid=None,data=None,msg=21,owner=10,policy=None,selected=None):
        return self.store.register_objective(oid or self.oid,
            self.data if data is None else data,owner=owner,policy=policy or self.p,
            message_id=msg,selected=self.f.selected() if selected is None else selected)

    def show(self,oid=None):
        return self.store.show_objective(oid or self.oid,owner=10,policy=self.p,
                                         selected=self.f.selected())

    def start(self,sha,*,oid=None,msg=22,planning=True):
        return self.f.a.start_standing(oid or self.oid,sha,owner=10,policy=self.p,
                                       message_id=msg,planning=planning)

    def context(self,oid):
        with self.f.k.transaction() as db:
            return self.f.l._context(db,oid,10,self.p)

    def test_new_pin_does_not_change_old_objective_or_grant_history(self):
        sha=self.register()
        self.assertEqual(self.register(),sha)
        restarted=ProjectGatewayScope(self.f.k)
        self.assertEqual(restarted.show_objective(self.oid,owner=10,policy=self.p,
                         selected=self.f.selected()),self.show())
        self.assertEqual(self.show()["scope_sha256"],sha)
        self.assertEqual(self.show()["contract"]["scope"],self.data)
        self.assertEqual(digest(self.show()["contract"]),sha)
        self.assertFalse(self.show()["execution_authorized"])
        self.assertFalse(self.show()["root_observed"])
        self.assertEqual(self.f.show(),self.old)
        self.assertEqual(self.show(self.f.oid),self.old)
        self.assertEqual(self.context(self.oid)["gateway_scope"]["scope_sha256"],sha)
        self.assertEqual(self.context(self.f.oid)["gateway_scope"]["scope_sha256"],self.a.sha)
        self.assertIsNone(self.a.tick())
        self.assertIsNone(self.f.m.latest(self.p))
        with self.f.k.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM project_agency_grants").fetchone(),(1,))
            self.assertEqual(db.execute("SELECT count(*) FROM project_agency_debits").fetchone(),(0,))

    def test_scope_is_immutable_and_exact_receipt_idempotent(self):
        self.register()
        with self.assertRaisesRegex(ValueError,"gateway_objective_scope_exists"):
            self.register(msg=22)
        with self.assertRaisesRegex(ValueError,"project_source_conflict"):
            self.register(data={**self.data,"paths":["new_a.py"]})

    def test_wrong_owner_repo_and_unselected_route_denied(self):
        for kwargs in (dict(owner=11),dict(data={**self.data,"repository_id":100}),
                       dict(selected={}),dict(policy=replace(self.p,agency_gateway_projects=frozenset()))):
            with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):
                self.register(**kwargs)
        with self.f.k.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM project_gateway_objective_scopes").fetchone(),(0,))

    def test_old_objective_and_post_grant_registration_denied(self):
        with self.assertRaisesRegex(ValueError,"gateway_objective_not_fresh"):
            self.register(oid=self.f.oid)
        gid=self.start(self.a.sha,planning=False)
        self.f.a.revoke(gid,owner=10,policy=self.p,message_id=23)
        with self.assertRaisesRegex(ValueError,"gateway_objective_not_fresh"):
            self.register(msg=24)

    def test_scope_digest_cannot_cross_objectives(self):
        sha=self.register()
        another=self.objective(25)
        for objective,checksum in ((self.oid,self.a.sha),(self.f.oid,sha),(another,sha)):
            with self.subTest(objective=objective),self.assertRaisesRegex(ValueError,"agency_gateway_route_unavailable"):
                self.start(checksum,oid=objective)
        self.assertEqual(self.f.a.show(self.start(sha),owner=10,policy=self.p)["grant"]["gateway_scope_sha256"],sha)

    def test_owner_pin_reaches_planner_and_exact_child(self):
        sha=self.register()
        gid=self.start(sha)
        first=self.a.tick()
        self.assertEqual(first["kind"],"plan")
        c=self.f.l.claim(self.p)
        scope=c["context"]["gateway_scope"]
        self.assertEqual(scope,dict(repository="owner/repo",scope_sha256=sha,**self.data))
        source=dict(schema="project.gateway-planning-source.v1",contract=scope,
                    execution_authorized=False,files=[dict(path=p,text="x = 1\n",
                    blob_sha=blob_oid("blob",b"x = 1\n")) for p in scope["paths"]])
        wrong=deepcopy(source)
        wrong["contract"]=self.context(self.f.oid)["gateway_scope"]
        with self.assertRaises(ValueError):
            self.f.l.record_source(c,self.p,wrong)
        self.assertTrue(self.f.l.record_source(c,self.p,source))
        self.assertTrue(self.f.l.finish(c,self.p,decision=dict(request_sha256=c["request_sha256"],
            source_sha256=digest(source),reason="Independent work",ops=[op("a","new_a.py"),
            op("b","new_b.py")]),cid="new-root-plan"))
        self.assertEqual(self.f.l.status(c["id"],owner=10,policy=self.p)["state"],"applied")
        pv=self.store.preview_task(self.oid,"a",owner=10,policy=self.p,selected=self.f.selected())
        self.assertEqual(pv["base"],self.data["base"])
        out=self.a.tick()
        self.assertEqual((out["kind"],out["grant_id"]),("mission",gid))
        m=self.f.m.latest(self.p)
        child=m["agency_origin"]["gateway_contract"]
        self.assertEqual(child,dict(schema="project.gateway-child.v1",scope_sha256=sha,
            repository_id=99,base=self.data["base"],base_tree=self.data["base_tree"],paths=["new_a.py"]))
        self.f.a.revoke(gid,owner=10,policy=self.p,message_id=26)
        self.assertEqual(self.f.m.latest(self.p)["end_reason"],"agency_parent_revoked")

    def test_tampered_override_never_falls_back(self):
        sha=self.register()
        gid=self.start(sha)
        with self.f.k.transaction(write=True) as db:
            import json
            raw=db.execute("SELECT body FROM project_gateway_objective_scopes WHERE objective_id=?",
                           (self.oid,)).fetchone()[0]
            b=json.loads(raw)
            b["scope"]["paths"]=["new_a.py"]
            db.execute("UPDATE project_gateway_objective_scopes SET body=?,sha256=? WHERE objective_id=?",
                       (canonical(b),digest(b),self.oid))
        with self.assertRaisesRegex(ValueError,"gateway_objective_scope_receipt"):
            self.show()
        self.assertEqual(self.f.a.show(gid,owner=10,policy=self.p)["state"],"gateway_route_unavailable")
        self.assertIsNone(self.a.tick())
        self.assertEqual(self.show(self.f.oid),self.old)

    def test_existing_manual_plan_or_graph_prevents_repinning(self):
        self.f.g.revise(self.oid,dict(base_revision=0,ops=[op("old","a.py")]),
                        owner=10,policy=self.p,message_id=22)
        with self.assertRaisesRegex(ValueError,"gateway_objective_not_fresh"):
            self.register(msg=23)
        another=self.objective(24)
        self.f.l.request(another,owner=10,policy=self.p,message_id=25)
        with self.assertRaisesRegex(ValueError,"gateway_objective_not_fresh"):
            self.register(oid=another,msg=26)

    def test_pinned_objective_cannot_use_legacy_allowance(self):
        self.register()
        for plans,missions in ((1,0),(0,1)):
            with self.assertRaisesRegex(ValueError,"gateway_objective_scope_required"):
                self.f.a.start(self.oid,10,plans,missions,owner=10,policy=self.p,message_id=22)
        self.assertIsNone(self.a.tick())
