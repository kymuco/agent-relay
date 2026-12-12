"""Factory-10.1c controlled journal and fixed-read tests; no external calls."""
from base64 import b64encode
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock

from github_gateway_read import GitHubReadAdapter, TREE, BLOB, oid, tree_oid, REGULAR
from project_kernel import canonical
from project_planning import parse, prompt
from project_gateway_planning import observe, validate_snapshot, validate_ops
import test_project_gateway_admission as fixture


def op(key, path, *, deps=(), action="add"):
    return dict(op=action, key=key, title=key, description="Improve "+key,
                criteria=["Preserve behavior"], priority=50, depends_on=list(deps),
                gateway_paths=[path])


class ScopedPlanningTests(TestCase):
    def setUp(self):
        self.a=fixture.RemoteAgencyTests()
        self.addCleanup(self.a.doCleanups)
        self.a.setUp()
        self.f=self.a.f
        self.f.l.scoped_exchange=getattr(self,"scoped_exchange",False)
        self.oid=self.f.k.objective(self.f.pid,"Improve source",["Preserve behavior"],
                                    owner=10,policy=self.f.p,message_id=20)
        self.gid=self.f.a.start_standing(self.oid,self.a.sha,owner=10,policy=self.f.p,
                                        message_id=21,planning=True)
        self.assertEqual(self.a.tick()["kind"],"plan")
        self.c=self.f.l.claim(self.f.p)
        self.assertIsNotNone(self.c)
        contract=self.c["context"]["gateway_scope"]
        self.source=dict(schema="project.gateway-planning-source.v1",contract=contract,
                         execution_authorized=False,files=[
                             dict(path=p,text="x = 1\n",blob_sha=oid("blob",b"x = 1\n"))
                             for p in contract["paths"]])
        self.sha=validate_snapshot(contract,self.source)

    def decision(self,ops,sha=None):
        return dict(request_sha256=self.c["request_sha256"],reason="Useful work",
                    source_sha256=self.sha if sha is None else sha,ops=ops)

    def finish(self,ops,sha=None):
        self.assertTrue(self.f.l.finish(self.c,self.f.p,decision=self.decision(ops,sha),
                                       cid="fresh-plan"))
        return self.f.l.status(self.c["id"],owner=10,policy=self.f.p)["state"]

    def view(self):
        return self.f.g.snapshot(self.oid,owner=10,policy=self.f.p)

    def save(self):
        self.assertTrue(self.f.l.record_source(self.c,self.f.p,self.source))

    def test_verified_source_receipt_and_automatic_mission(self):
        self.assertEqual(self.c["context"]["tasks"],[])
        self.assertIn(self.sha,prompt(self.c,self.source))
        self.save()
        with self.assertRaises(ValueError):
            self.f.l.record_source(self.c,self.f.p,self.source)
        self.assertEqual(self.finish([op("first","a.py"),op("second","src/b.py")]),"applied")
        self.assertEqual({t["readiness"] for t in self.view()["tasks"]},{"ready"})
        child=self.a.tick()
        self.assertEqual(child["kind"],"mission")
        self.assertEqual(child["grant_id"],self.gid)
        self.assertEqual(self.f.m.latest(self.f.p)["agency_origin"]["gateway_contract"]["paths"],["a.py"])

    def test_source_receipt_precedes_model_egress(self):
        with self.assertRaises(ValueError):
            self.f.l.turn(self.c,source=self.source)
        self.f.l.send.assert_not_called()
        self.save()
        other=deepcopy(self.source)
        other["files"][0]["text"]="other"
        other["files"][0]["blob_sha"]=oid("blob",b"other")
        with self.assertRaises(ValueError):
            self.f.l.turn(self.c,source=other)
        self.f.l.send.assert_not_called()

    def test_missing_receipt_no_patch_or_mission(self):
        self.assertEqual(self.finish([op("first","a.py")]),"failed")
        self.assertEqual(self.view()["tasks"],[])
        self.assertIsNone(self.a.tick())

    def test_wrong_digest_no_patch_or_mission(self):
        self.save()
        self.assertEqual(self.finish([op("first","a.py")],"0"*64),"failed")
        self.assertEqual(self.view()["tasks"],[])
        self.assertIsNone(self.a.tick())

    def test_scope_dependency_and_overlap_denied(self):
        for ops in ([op("bad","outside.py")],
                    [op("first","a.py"),op("second","a.py")],
                    [op("first","a.py"),op("second","src/b.py",deps=["first"])],
                    [{k:v for k,v in op("first","a.py").items() if k!="gateway_paths"}]):
            with self.subTest(ops=ops),self.assertRaises(ValueError):
                parse(canonical(self.decision(ops)),self.c)
        self.save()
        self.assertEqual(self.finish([op("bad","outside.py")]),"failed")
        self.assertIsNone(self.a.tick())

    def test_revoked_after_read_does_not_apply(self):
        self.save()
        self.f.a.revoke(self.gid,owner=10,policy=self.f.p,message_id=22)
        self.f.l.finish(self.c,self.f.p,decision=self.decision([op("first","a.py")]),
                        cid="fresh-plan")
        self.assertEqual(self.view()["tasks"],[])
        self.assertIsNone(self.a.tick())

    def test_source_tampering_rejected(self):
        self.save()
        with self.f.k.transaction(write=True) as db:
            db.execute("UPDATE project_planning_sources SET body='{}' WHERE request_id=?",
                       (self.c["id"],))
        self.assertEqual(self.finish([op("first","a.py")]),"failed")
        self.assertIsNone(self.a.tick())

    def test_no_change_is_idle(self):
        self.save()
        self.assertEqual(self.finish([]),"no_change")
        self.assertEqual(self.view()["tasks"],[])
        self.assertIsNone(self.a.tick())

    def test_accepted_path_cannot_be_reused(self):
        context=deepcopy(self.c["context"])
        context["tasks"]=[dict(key="old",state="accepted",gateway_paths=["a.py"])]
        with self.assertRaises(ValueError):
            validate_ops(context,[op("new","a.py")])
        with self.assertRaises(ValueError):
            validate_ops(context,[op("old","a.py",action="revise")])
        validate_ops(context,[op("new","src/b.py")])


class SourceReadTests(TestCase):
    def setUp(self):
        self.adapter=GitHubReadAdapter("fixture-token-with-no-credentials")
        self.text="def f():\n    return 1\n"
        self.blob=oid("blob",self.text.encode())
        root=tree_oid([("a.py",REGULAR,self.blob)])
        self.contract=dict(repository="owner/repo",repository_id=99,
                           base=dict(ref="refs/heads/main",sha="a"*40),
                           base_tree=root,paths=["a.py"],scope_sha256="c"*64)
        self.root=dict(repository_node_id="R_fixture")
        self.adapter.project_root=Mock(return_value=self.root)
        self.tree=dict(__typename="Tree",oid=root,entries=[
            dict(nameRaw=b64encode(b"a.py").decode(),mode=REGULAR,oid=self.blob)])
        self.body=dict(__typename="Blob",oid=self.blob,isBinary=False,isTruncated=False,
                       byteSize=len(self.text.encode()),text=self.text)
        self.adapter._query=Mock(side_effect=self.query)

    def query(self,query,variables):
        if query==TREE:
            obj=self.tree
        elif query==BLOB:
            obj=self.body
        else:
            self.fail("Unexpected query")
        return dict(node=dict(id="R_fixture",databaseId=99,nameWithOwner="owner/repo",object=obj))

    def test_read_exact_pinned_tree_and_blob(self):
        source=observe(self.adapter,self.contract,permitted=lambda:True)
        self.assertEqual(source["files"],[dict(path="a.py",blob_sha=self.blob,text=self.text)])
        self.assertEqual(self.adapter.project_root.call_count,2)
        self.assertEqual(self.adapter._query.call_count,2)
        self.assertFalse(source["execution_authorized"])

    def test_tampered_blob_or_tree_denied(self):
        self.body["text"]="changed"
        with self.assertRaises(ValueError):
            observe(self.adapter,self.contract,permitted=lambda:True)
        self.body["text"]=self.text
        self.tree["entries"]=[]
        with self.assertRaises(ValueError):
            observe(self.adapter,self.contract,permitted=lambda:True)

    def test_changed_root_and_revocation_denied(self):
        self.adapter.project_root.side_effect=[self.root,None]
        with self.assertRaises(ValueError):
            observe(self.adapter,self.contract,permitted=lambda:True)
        self.adapter.project_root.side_effect=None
        self.adapter._query.reset_mock()
        with self.assertRaises(ValueError):
            observe(self.adapter,self.contract,permitted=lambda:False)
        self.adapter._query.assert_not_called()
