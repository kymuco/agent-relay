"""Pure SEC-02a policy tests, no connector or remote effects."""
import json
from dataclasses import replace
from unittest import TestCase
from capability_gateway import Grant,Facts,evaluate,parse_request,RequestRejected,SCHEMA


class GatewayPolicyTests(TestCase):
    def setUp(self):
        self.g=Grant("a"*32,"b"*64,"bot-5",10,-123,2,"owner/repo",55,
            "agentrelay/bot-5/mission-"+"c"*32,"d"*40,("src/a.py","tests/test_a.py"),
            ("read_file","create_branch","commit_files"),100,200,5)
        self.f=Facts(True,2,10,-123,"bot-5",150,55,True,"e"*40,0)

    def request(self,op="commit_files",**kw):
        v=dict(schema=SCHEMA,request_id="f"*32,authority_sha256=self.g.digest(),
            operation=op,repository=self.g.repository,branch=self.g.branch,
            expected_sha=self.f.head_sha)
        if op=="commit_files":
            v["edits"]=[dict(path="src/a.py",expected_blob="1"*40,text="print(1)\n")]
        elif op=="read_file":
            v["path"]="src/a.py"
        v.update(kw)
        return json.dumps(v)

    def decision(self,raw=None,g=None,f=None):
        return evaluate(g or self.g,raw or self.request(),f or self.f)

    def test_allow_preview_is_not_a_ticket_and_digest_binds_content(self):
        a=self.decision()
        self.assertEqual(a.outcome,"allow_preview")
        self.assertFalse(a.execution_authorized)
        b=self.decision(self.request(edits=[dict(path="src/a.py",expected_blob="1"*40,text="changed")]))
        self.assertNotEqual(a.request_sha256,b.request_sha256)
        self.assertEqual(len(a.request_sha256),64)

    def test_live_scope_and_budget(self):
        for facts in (replace(self.f,active=False),replace(self.f,generation=3),
                      replace(self.f,now=200),replace(self.f,now=99),
                      replace(self.f,owner=11),replace(self.f,chat=1),
                      replace(self.f,agent_id="bot-6"),replace(self.f,repository_id=56),
                      replace(self.f,used_operations=5),replace(self.f,used_operations=True)):
            with self.subTest(facts=facts):
                self.assertEqual(self.decision(f=facts).outcome,"deny")

    def test_repository_branch_head_and_authority_bound(self):
        for kw in (dict(repository="other/repo"),dict(branch="agentrelay/bot-5/"+"a"*32),
                   dict(expected_sha="0"*40),dict(authority_sha256="0"*64)):
            self.assertEqual(self.decision(self.request(**kw)).outcome,"deny")
        self.assertEqual(self.decision(f=replace(self.f,branch_observed=False)).outcome,"deny")

    def test_exact_paths_no_traversal_aliases_or_protected_files(self):
        for path in ("src/other.py","SRC/a.py","../a.py","src/../a.py","src\\a.py",
                     "/src/a.py","src/a.py/child","src/%61.py",".git/config",
                     ".github/workflows/ci.yml",".gitmodules","src/CON.py","src/a.py."):
            with self.subTest(path=path):
                self.assertEqual(self.decision(self.request(edits=[dict(path=path,
                    expected_blob=None,text="x")])).outcome,"deny")
        self.assertFalse(replace(self.g,paths=(".github/workflows/ci.yml",)).valid())

    def test_branch_creation_requires_observed_absence(self):
        raw=self.request("create_branch",expected_sha=self.g.base_sha)
        self.assertEqual(self.decision(raw).outcome,"deny")
        f=replace(self.f,head_sha=None)
        self.assertEqual(self.decision(raw,f=f).outcome,"allow_preview")
        self.assertEqual(self.decision(raw,f=replace(f,branch_observed=False)).outcome,"deny")

    def test_reads_pinned_to_exact_base_or_head(self):
        self.assertEqual(self.decision(self.request("read_file")).outcome,"allow_preview")
        self.assertEqual(self.decision(self.request("read_file",expected_sha=self.g.base_sha)).outcome,"allow_preview")
        self.assertEqual(self.decision(self.request("read_file",expected_sha="0"*40)).outcome,"deny")

    def test_no_arbitrary_operations_or_extra_fields(self):
        for raw in (self.request("merge"),self.request("delete_branch"),self.request(url="https://example.com"),
                    self.request(force=True),self.request(command="git push"),
                    self.request().replace('"schema":','"schema":"duplicate","schema":',1)):
            self.assertEqual(self.decision(raw).outcome,"deny")

    def test_edits_are_bounded_and_canonical(self):
        item=dict(path="src/a.py",expected_blob=None,text="")
        for edits in ([],[item,item],[item,{**item,"path":"SRC/a.py"}],
                      [{**item,"text":"x"*65537}],[{**item,"text":"\x00"}],
                      [{**item,"expected_blob":True}],[{**item,"mode":"120000"}]):
            self.assertEqual(self.decision(self.request(edits=edits)).outcome,"deny")

    def test_read_only_grant_cannot_commit(self):
        g=replace(self.g,operations=("read_file",))
        self.assertEqual(self.decision(self.request(authority_sha256=g.digest()),g=g).outcome,"deny")
        self.assertEqual(self.decision(self.request("read_file",authority_sha256=g.digest()),g=g).outcome,"allow_preview")
