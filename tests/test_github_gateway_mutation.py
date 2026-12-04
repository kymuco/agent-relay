"""SEC-02b2: simulated GraphQL transport, never live GitHub mutations."""
from base64 import b64decode
from dataclasses import replace
from unittest import TestCase
from github_gateway_mutation import GitHubMutationAdapter,CREATE,COMMIT
from github_gateway_read import ObservationRejected,oid
import test_github_gateway_read as fixture
from test_github_gateway_read import FakeOpener,tree


class MutationTests(TestCase):
    def setUp(self):
        self.f=fixture.ReadAdapterTests()
        self.f.setUp()
        self.g,self.facts=self.f.g,self.f.f
        self.sub,_=tree([("a.py",0o100644,oid("blob",b"changed\n")),
                         ("new.py",0o100644,oid("blob",b"new\n"))])
        self.expected,_=tree([("src",0o40000,self.sub)])
        self.admitted=[]
        self.live=True

    def adapter(self,*responses):
        self.opener=FakeOpener(responses)
        return GitHubMutationAdapter("x"*32,opener=self.opener)

    def begin(self,s):
        if any(x.request_id==s.request_id for x in self.admitted):
            return False
        self.admitted.append(s)
        return True

    def run_adapter(self,a,raw=None,**kw):
        return a.execute(self.g,raw or self.f.request(),self.facts,
            permitted=kw.get("permitted",lambda:self.live),
            begin_submission=kw.get("begin_submission",self.begin))

    def inputs(self):
        return [self.f.scope(),self.f.obj(self.f.root_tree),self.f.obj(self.f.subtree)]

    def receipt(self,*,sha=None,expected=None,parents=None,**kw):
        sha=sha or "9"*40
        expected=expected or self.expected
        ref=dict(**self.f.repo["ref"])
        ref.update(repository=self.f.identity,target=dict(__typename="Commit",oid=sha,tree=dict(oid=expected)))
        commit=dict(oid=sha,tree=dict(oid=expected),repository=self.f.identity,
            parents=parents if parents is not None else dict(totalCount=1,nodes=[dict(oid=self.f.head)]),
            messageHeadline="AgentRelay gateway "+"f"*32)
        return dict(data=dict(createCommitOnBranch=dict(clientMutationId="f"*32,ref=ref,commit=commit,**kw)))

    def test_exact_commit_cas_and_full_tree_receipt(self):
        a=self.adapter(*self.inputs(),self.receipt())
        result=self.run_adapter(a)
        self.assertEqual(result.state,"observed")
        self.assertEqual(result.tree_sha,self.expected)
        self.assertEqual(result.commit_sha,"9"*40)
        self.assertEqual(len(self.admitted),1)
        self.assertEqual(result.submission.expected_tree,self.expected)
        sent=self.opener.calls[-1][1]
        self.assertEqual(sent["query"],COMMIT)
        i=sent["variables"]["input"]
        self.assertEqual(i["expectedHeadOid"],self.f.head)
        self.assertEqual(i["branch"],{"id":"REF_fixture"})
        self.assertEqual([x["path"] for x in i["fileChanges"]["additions"]],["src/a.py","src/new.py"])
        self.assertEqual(b64decode(i["fileChanges"]["additions"][0]["contents"]),b"changed\n")
        self.assertNotIn("deletions",i["fileChanges"])

    def test_create_branch_uses_only_pinned_repo_and_base(self):
        ref=dict(id="new_ref",name=self.g.branch,prefix="refs/heads/",repository=self.f.identity,
                 target=dict(__typename="Commit",oid=self.g.base_sha,tree=dict(oid=self.f.root)))
        receipt=dict(data=dict(createRef=dict(clientMutationId="f"*32,ref=ref)))
        a=self.adapter(self.f.scope(ref=None),receipt)
        r=self.run_adapter(a,self.f.request("create_branch",expected_sha=self.g.base_sha))
        self.assertEqual(r.state,"observed")
        sent=self.opener.calls[-1][1]
        self.assertEqual(sent["query"],CREATE)
        self.assertEqual(sent["variables"]["input"],dict(repositoryId="R_fixture",
            name="refs/heads/"+self.g.branch,oid=self.g.base_sha,clientMutationId="f"*32))

    def test_denied_or_repeated_reservation_never_posts(self):
        a=self.adapter(*self.inputs())
        self.assertEqual(self.run_adapter(a,begin_submission=lambda _:False).state,"not_submitted")
        self.assertEqual(len(self.opener.calls),3)
        a=self.adapter(*self.inputs(),self.receipt())
        self.assertEqual(self.run_adapter(a).state,"observed")
        a=self.adapter(*self.inputs())
        self.assertEqual(self.run_adapter(a).state,"not_submitted")
        self.assertEqual(len(self.opener.calls),3)

    def test_cas_error_and_wrong_tree_are_uncertain_no_retry(self):
        for response in (dict(errors=[dict(message="HEAD changed")]),
                         self.receipt(expected="0"*40),
                         self.receipt(parents=dict(totalCount=2,nodes=[dict(oid=self.f.head),dict(oid="a"*40)]))):
            self.admitted=[]
            a=self.adapter(*self.inputs(),response)
            r=self.run_adapter(a)
            self.assertEqual(r.state,"uncertain")
            self.assertIsNone(r.commit_sha)
            self.assertEqual(len(self.opener.calls),4)

    def test_preflight_mismatch_never_reserves_or_posts(self):
        a=self.adapter(*self.inputs())
        with self.assertRaisesRegex(ObservationRejected,"blob_precondition"):
            self.run_adapter(a,self.f.request(edits=[dict(path="src/a.py",expected_blob=None,text="x")]))
        self.assertEqual(self.admitted,[])
        self.assertEqual(len(self.opener.calls),3)

    def test_stop_after_reservation_consumes_attempt_without_post(self):
        def begin(s):
            accepted=self.begin(s)
            self.live=False
            return accepted
        a=self.adapter(*self.inputs())
        r=self.run_adapter(a,begin_submission=begin)
        self.assertEqual(r.state,"not_submitted")
        self.assertEqual(len(self.admitted),1)
        self.assertEqual(len(self.opener.calls),3)

    def test_stop_after_post_preserves_only_historical_receipt(self):
        a=self.adapter(*self.inputs(),self.receipt())
        r=self.run_adapter(a,permitted=lambda:len(self.opener.calls)<4)
        self.assertEqual(r.state,"observed")
        self.assertFalse(r.authority_live_after)

    def test_new_nested_directory_tree_and_untouched_sibling(self):
        from github_gateway_read import edited_tree
        other=oid("blob",b"unmodified")
        root,_=tree([("keep",0o100755,other)])
        sub,_=tree([("x",0o100644,oid("blob",b"x"))])
        expected,_=tree([("keep",0o100755,other),("new",0o40000,sub)])
        self.assertEqual(edited_tree(root,[("new/x","x")],lambda sha:(("keep",0o100755,other),)),expected)
