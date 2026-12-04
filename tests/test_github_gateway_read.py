"""Offline HTTP fixtures: no GitHub token or network effects."""
from base64 import b64encode
from dataclasses import replace
import io
import json
from unittest import TestCase
from capability_gateway import Grant,Facts,SCHEMA
from github_gateway_read import GitHubReadAdapter,ObservationRejected,oid,SCOPE,TREE,BLOB,API


class FakeOpener:
    def __init__(self, responses):
        self.responses=list(responses)
        self.calls=[]

    def open(self,request,timeout):
        self.calls.append((request.full_url,json.loads(request.data)))
        if not self.responses:
            raise AssertionError("unexpected network request")
        return io.BytesIO(json.dumps(self.responses.pop(0)).encode())


def tree(entries):
    rows=sorted(entries,key=lambda e:e[0]+("/" if e[1]==0o40000 else ""))
    body=b"".join(format(mode,"o").encode()+b" "+name.encode()+b"\0"+bytes.fromhex(sha)
        for name,mode,sha in rows)
    sha=oid("tree",body)
    return sha,dict(__typename="Tree",oid=sha,entries=[
        dict(nameRaw=b64encode(name.encode()).decode(),mode=mode,oid=blob) for name,mode,blob in rows])


class ReadAdapterTests(TestCase):
    def setUp(self):
        self.g=Grant("a"*32,"b"*64,"bot-5",10,-123,2,"owner/repo",55,
            "agentrelay/bot-5/mission-"+"c"*32,"d"*40,("src/a.py","src/new.py"),
            ("read_file","create_branch","commit_files"),100,200,5)
        self.f=Facts(True,2,10,-123,"bot-5",150,0,False,None,0)
        self.head="e"*40
        self.sha=oid("blob",b"print(1)\n")
        self.sub,self.subtree=tree([("a.py",0o100644,self.sha)])
        self.root,self.root_tree=tree([("src",0o40000,self.sub)])
        self.identity=dict(id="R_fixture",databaseId=55,nameWithOwner="Owner/Repo")
        self.repo=dict(**self.identity,defaultBranchRef=dict(name="main"),
            ref=dict(id="REF_fixture",name=self.g.branch,prefix="refs/heads/",
                target=dict(__typename="Commit",oid=self.head,tree=dict(oid=self.root))),
            base=dict(__typename="Commit",oid=self.g.base_sha,tree=dict(oid=self.root)))

    def request(self,op="commit_files",**kw):
        v=dict(schema=SCHEMA,request_id="f"*32,authority_sha256=self.g.digest(),
            operation=op,repository=self.g.repository,branch=self.g.branch,expected_sha=self.head)
        if op=="commit_files":
            v["edits"]=[dict(path="src/a.py",expected_blob=self.sha,text="changed\n"),
                        dict(path="src/new.py",expected_blob=None,text="new\n")]
        elif op=="read_file":
            v["path"]="src/a.py"
        v.update(kw)
        return json.dumps(v)

    def scope(self,**kw):
        return dict(data=dict(repository={**self.repo,**kw}))

    def obj(self,obj,**kw):
        return dict(data=dict(node={**self.identity,**kw,"object":obj}))

    def adapter(self,*responses):
        self.opener=FakeOpener(responses)
        return GitHubReadAdapter("x"*32,opener=self.opener)

    def run_adapter(self,a,raw=None,**kw):
        return a.preflight(self.g,raw or self.request(),kw.get("facts",self.f),
            permitted=kw.get("permitted",lambda:True))

    def test_commit_preflight_checks_exact_blob_and_absence(self):
        a=self.adapter(self.scope(),self.obj(self.root_tree),self.obj(self.subtree))
        p=self.run_adapter(a)
        self.assertEqual([(f.path,f.blob_sha) for f in p.files],
            [("src/a.py",self.sha),("src/new.py",None)])
        self.assertFalse(p.execution_authorized)
        self.assertEqual([c[1]["query"] for c in self.opener.calls],[SCOPE,TREE,TREE])
        self.assertTrue(all(c[0]==API for c in self.opener.calls))

    def test_wrong_scope_never_queries(self):
        a=self.adapter()
        with self.assertRaises(ObservationRejected):
            self.run_adapter(a,self.request(repository="other/repo"))
        with self.assertRaises(ObservationRejected):
            self.run_adapter(a,facts=replace(self.f,active=False))
        self.assertEqual(self.opener.calls,[])

    def test_no_inferred_branch_absence(self):
        raw=self.request("create_branch",expected_sha=self.g.base_sha)
        for scope in (dict(data=dict(repository={k:v for k,v in self.repo.items() if k!="ref"})),
                      dict(errors=[dict(message="not authorized")],data=dict(repository=None)),
                      self.scope(databaseId=56),self.scope(defaultBranchRef=dict(name=self.g.branch))):
            with self.subTest(scope=scope):
                with self.assertRaises(ObservationRejected):
                    self.run_adapter(self.adapter(scope),raw)
        self.assertIsNone(self.run_adapter(self.adapter(self.scope(ref=None)),raw).head_sha)

    def test_partial_tree_cannot_prove_absence(self):
        a=self.adapter(self.scope(),self.obj(self.root_tree),self.obj({**self.subtree,"entries":[]}))
        with self.assertRaisesRegex(ObservationRejected,"tree_incomplete_or_changed"):
            self.run_adapter(a)

    def test_nonregular_or_case_alias_denied(self):
        for name,mode in (("a.py",0o120000),("a.py",0o100755),("A.py",0o100644)):
            sub,subtree=tree([(name,mode,self.sha)])
            root,root_tree=tree([("src",0o40000,sub)])
            ref={**self.repo["ref"],"target":dict(__typename="Commit",oid=self.head,tree=dict(oid=root))}
            a=self.adapter(self.scope(ref=ref),self.obj(root_tree),self.obj(subtree))
            with self.assertRaises(ObservationRejected):
                self.run_adapter(a)

    def test_expected_blob_and_repository_identity_rechecked(self):
        a=self.adapter(self.scope(),self.obj(self.root_tree),self.obj(self.subtree))
        with self.assertRaisesRegex(ObservationRejected,"blob_precondition"):
            self.run_adapter(a,self.request(edits=[dict(path="src/a.py",expected_blob=None,text="x")]))
        a=self.adapter(self.scope(),self.obj(self.root_tree,databaseId=56))
        with self.assertRaisesRegex(ObservationRejected,"repository_identity"):
            self.run_adapter(a)

    def test_read_only_exact_blob_hash(self):
        blob=dict(__typename="Blob",oid=self.sha,byteSize=9,isBinary=False,isTruncated=False,text="print(1)\n")
        a=self.adapter(self.scope(),self.obj(self.root_tree),self.obj(self.subtree),self.obj(blob))
        p=self.run_adapter(a,self.request("read_file"))
        self.assertEqual(p.files[0].text,"print(1)\n")
        a=self.adapter(self.scope(),self.obj(self.root_tree),self.obj(self.subtree),self.obj({**blob,"text":"print(2)\n"}))
        with self.assertRaisesRegex(ObservationRejected,"blob_identity"):
            self.run_adapter(a,self.request("read_file"))

    def test_stop_between_reads(self):
        a=self.adapter(self.scope())
        with self.assertRaisesRegex(ObservationRejected,"authority_changed"):
            self.run_adapter(a,permitted=lambda:len(self.opener.calls)==0)
        self.assertEqual(len(self.opener.calls),1)
