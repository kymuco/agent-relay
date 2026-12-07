"""PA-01a: real project journal, scoped metadata, no execution admission."""
from dataclasses import replace
import json
import unittest

from project_gateway_scope import ProjectGatewayScope,digest,normalize
import test_project_agency_admission as fixture


class GatewayScopeTests(unittest.TestCase):
    setUp=fixture.AtomicAgencyTests.setUp
    candidate=fixture.AtomicAgencyTests.candidate
    admit=fixture.AtomicAgencyTests.admit
    used=fixture.AtomicAgencyTests.used

    def scope(self):
        return dict(repository_id=99,base=dict(ref="refs/heads/main",sha="a"*40),
                    base_tree="b"*40,paths=["src/b.py","a.py"])

    def selected(self):
        return {"demo":("owner/repo",99)}

    def store(self):
        return ProjectGatewayScope(self.k)

    def register(self,store=None,body=None,msg=10,selected=None):
        return (store or self.store()).register(self.pid,body if body is not None else self.scope(),
            owner=10,policy=self.p,message_id=msg,selected=self.selected() if selected is None else selected)

    def show(self,store=None,policy=None,selected=None):
        return (store or self.store()).show(self.pid,owner=10,policy=policy or self.p,
            selected=self.selected() if selected is None else selected)

    def set_paths(self,paths,msg=11,rev=1,description="Work a"):
        op=dict(op="revise",key="a",title="A",description=description,criteria=["Check"],
                priority=50,depends_on=[])
        if paths is not None:
            op["gateway_paths"]=paths
        return self.g.revise(self.oid,dict(base_revision=rev,ops=[op]),
            owner=10,policy=self.p,message_id=msg)

    def preview(self,store=None):
        return (store or self.store()).preview_task(self.oid,"a",owner=10,
            policy=self.p,selected=self.selected())

    def test_pa01a_scope_persists_and_replays_without_authority(self):
        sha=self.register()
        restarted=self.store()
        self.assertEqual(self.register(restarted),sha)
        v=self.show(restarted)
        self.assertEqual(v["scope_sha256"],sha)
        self.assertEqual(digest(v["contract"]),sha)
        self.assertEqual(v["contract"]["scope"]["paths"],["a.py","src/b.py"])
        self.assertTrue(v["route_current"])
        self.assertFalse(v["root_observed"])
        self.assertFalse(v["execution_authorized"])
        self.assertFalse(self.show(selected={})["route_current"])
        self.assertFalse(self.show(selected={"demo":("owner/repo",100)})["route_current"])
        self.assertFalse(self.show(policy=replace(self.p,projects={"demo":"owner/changed"}))["route_current"])
        with self.assertRaisesRegex(ValueError,"gateway_project_scope_exists"):
            self.register(msg=12)
        with self.assertRaisesRegex(ValueError,"project_source_conflict"):
            self.register(body={**self.scope(),"paths":["a.py"]})
        self.assertEqual(self.used(),0)
        self.assertIsNone(self.m.latest(self.p))
        with self.k.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM project_gateway_scopes").fetchone(),(1,))
            self.assertEqual(db.execute("SELECT count(*) FROM project_agency_grants").fetchone(),(1,))

    def test_pa01a_invalid_scope_and_owner_or_route_fail_closed(self):
        for patch in ({"repository_id":True},{"base_tree":"x"*40},
                {"base":{"ref":"refs/heads/agentrelay/bot-5/mission-abc","sha":"a"*40}},
                {"base":{"ref":"refs/heads/main//bad","sha":"a"*40}},
                {"paths":[".github/workflows/ci.yml"]},{"paths":["../a.py"]},
                {"paths":["a.py","A.py"]},{"paths":["a","a/b.py"]},
                {"paths":[]},{"merge_allowed":True}):
            with self.subTest(patch=patch),self.assertRaises(ValueError):
                normalize({**self.scope(),**patch})
        with self.assertRaisesRegex(ValueError,"gateway_project_route_mismatch"):
            self.register(selected={"demo":("owner/repo",100)})
        with self.assertRaisesRegex(ValueError,"project_not_found"):
            self.store().register(self.pid,self.scope(),owner=11,policy=self.p,
                message_id=10,selected=self.selected())
        with self.k.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM project_gateway_scopes").fetchone(),(0,))

    def test_pa01a_task_paths_are_metadata_and_block_legacy_route(self):
        before=self.candidate()
        self.assertIsNotNone(before)
        self.register()
        self.set_paths(["a.py"])
        pv=self.preview()
        self.assertEqual(pv["paths"],["a.py"])
        self.assertEqual(pv["repository_id"],99)
        self.assertEqual(pv["base"],self.scope()["base"])
        self.assertFalse(pv["execution_authorized"])
        self.assertNotEqual(pv["fingerprint"],before["fingerprint"])
        self.assertIsNone(self.candidate())
        self.assertEqual(self.d.preview(self.gid,owner=10,policy=self.p)["reason"],
                         "gateway_task_route_not_admitted")
        with self.assertRaises(ValueError):
            self.admit(before)
        self.assertEqual(self.used(),0)
        self.assertIsNone(self.m.latest(self.p))
        # An ordinary planner revision cannot silently remove path fencing.
        self.set_paths(None,msg=12,rev=2,description="Revised work a")
        after=self.preview()
        self.assertEqual(after["paths"],["a.py"])
        self.assertNotEqual(after["fingerprint"],pv["fingerprint"])
        self.assertIsNone(self.candidate())

    def test_pa01a_preview_denies_outside_scope_and_pause(self):
        self.register()
        self.set_paths(["other.py"])
        with self.assertRaisesRegex(ValueError,"gateway_project_task_scope"):
            self.preview()
        self.set_paths(["a.py"],msg=12,rev=2)
        self.assertFalse(self.preview()["execution_authorized"])
        self.f.set_pause(self.pid,True,owner=10,policy=self.p,message_id=13)
        with self.assertRaisesRegex(ValueError,"gateway_project_paused"):
            self.preview()
        self.assertEqual(self.used(),0)

    def test_pa01a_scope_record_requires_exact_source_receipt(self):
        self.register()
        with self.k.transaction(write=True) as db:
            raw=db.execute("SELECT body FROM project_gateway_scopes").fetchone()[0]
            from project_kernel import canonical
            body=json.loads(raw)
            body["scope"]["paths"]=["extra.py"]
            db.execute("UPDATE project_gateway_scopes SET body=?,sha256=?",
                       (canonical(body),digest(body)))
        with self.assertRaisesRegex(ValueError,"gateway_project_scope_receipt"):
            self.show()
