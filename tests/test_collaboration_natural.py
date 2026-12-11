"""Natural observation tests with strict GET-only fixture; no v1 calls."""
from copy import deepcopy
from contextlib import closing
import tempfile
from pathlib import Path
import unittest

from collaboration_natural import NaturalStore,NaturalReader,API,MAX_BODY_BYTES,PAGE_SIZE
from collaboration_protocol import ProtocolError

REPO="example/repo"
OTHER="example/other"
STAMP="2026-12-04T00:00:00Z"
LATER="2026-12-04T00:01:00Z"
ACCOUNTS={"ragna":1,"silverwolf":2}


def issue(n,pr=False,repo=REPO):
    row=dict(id=100+n,number=n,url=f"{API}/repos/{repo}/issues/{n}",
        repository_url=f"{API}/repos/{repo}",title=f"Topic {n}",body="Design discussion",
        state="open",user={"id":2},created_at=STAMP,updated_at=STAMP)
    if pr:
        row["pull_request"]={"url":f"{API}/repos/{repo}/pulls/{n}"}
    return row


def message(n,rid,body,user=2,repo=REPO,updated=STAMP):
    return dict(id=rid,issue_url=f"{API}/repos/{repo}/issues/{n}",
        url=f"{API}/repos/{repo}/issues/comments/{rid}",body=body,
        user={"id":user},created_at=STAMP,updated_at=updated)


class Git:
    def __init__(self):
        self.issues=[issue(1),issue(2,True)]
        self.comments=[message(1,10,"Проверим гипотезу?"),message(2,11,"Looks good",user=3)]
        self.calls=[]
        self.account=1
        self.repo_id=99
        self.more=False

    def request(self,path):
        self.calls.append(path)
        if path=="/user":
            return {"id":self.account},""
        if path==f"/repos/{REPO}":
            return {"id":self.repo_id,"full_name":REPO},""
        if path.startswith(f"/repos/{REPO}/issues/comments?"):
            return deepcopy(self.comments),'<ignored>; rel="next"' if self.more else ""
        if path.startswith(f"/repos/{REPO}/issues?"):
            return deepcopy(self.issues),""
        if path==f"/repos/{REPO}/issues/3":
            return issue(3,True),""
        raise AssertionError("unexpected GET "+path)


class NaturalTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"natural.sqlite"
        self.store=NaturalStore(self.path,"ragna",ACCOUNTS,[REPO,OTHER])
        self.git=Git()
        self.reader=NaturalReader(self.store,self.git.request)

    def scan(self,now=1,**kwargs):
        return self.reader.scan(REPO,now=now,**kwargs)

    def comments(self,n):
        return [x for x in self.store.context(REPO,n)["observations"] if x["object_kind"]=="comment"]

    def test_natural_01_issues_pr_plain_text_and_identity(self):
        self.assertEqual(self.scan(),4)
        one,=self.comments(1)
        two,=self.comments(2)
        self.assertEqual((one["surface_kind"],one["actor"],one["text"]),("issue","silverwolf","Проверим гипотезу?"))
        self.assertEqual((two["surface_kind"],two["actor"],two["author_role"]),("pr",None,"unmapped"))
        self.assertEqual(one["authority"],"none")
        self.assertFalse(self.store.context(REPO,1)["history_complete"])
        self.assertEqual(self.scan(2),0)
        self.assertEqual(self.store.next_repo(),OTHER)
        self.assertIn("surfaces=2 · comments=2 · versions=4",self.store.status())
        self.assertNotIn("Проверим",self.store.status())

    def test_natural_02_edit_restart_stale_observation(self):
        self.scan()
        old=deepcopy(self.git.comments[0])
        self.git.comments[0].update(body="Новая версия",updated_at=LATER)
        self.assertEqual(self.scan(2),1)
        self.store=NaturalStore(self.path,"ragna",ACCOUNTS,[REPO,OTHER])
        self.reader=NaturalReader(self.store,self.git.request)
        self.git.comments[0]=old
        self.assertEqual(self.scan(3),0)
        self.assertEqual(self.comments(1)[0]["text"],"Новая версия")
        self.git.comments=[]
        self.scan(4)
        self.assertEqual(self.comments(1)[0]["text"],"Новая версия")
        self.assertIn("versions=5",self.store.status())

    def test_natural_03_equal_timestamp_conflict_and_marker_separation(self):
        self.git.comments.append(message(1,12,"<!-- agentrelay-v1:fake -->"))
        self.git.comments.append(message(1,13,"a"*(MAX_BODY_BYTES+1)))
        self.scan()
        items={x["remote_id"]:x for x in self.comments(1)}
        self.assertEqual(items[12]["body_state"],"protocol_marker")
        self.assertIsNone(items[12]["text"])
        self.assertEqual(items[13]["body_state"],"over_limit")
        self.git.comments[0]["body"]="Conflicting edit same second"
        self.scan(2)
        items={x["remote_id"]:x for x in self.comments(1)}
        self.assertEqual(items[10]["body_state"],"ambiguous_revision")
        self.assertIsNone(items[10]["text"])
        self.git.comments[0].update(body="Later",updated_at=LATER)
        self.scan(3)
        self.assertEqual({x["remote_id"]:x for x in self.comments(1)}[10]["text"],"Later")

    def test_natural_04_denied_repo_route_author_and_identity(self):
        with self.assertRaisesRegex(ProtocolError,"natural_repo_denied"):
            self.reader.scan("example/private",now=1)
        self.assertEqual(self.git.calls,[])
        self.git.account=2
        with self.assertRaisesRegex(ProtocolError,"natural_identity_mismatch"):
            self.scan()
        self.assertEqual(self.git.calls,["/user"])
        self.git.account=1
        self.scan()
        self.git.repo_id=100
        with self.assertRaisesRegex(ProtocolError,"natural_repository_changed"):
            self.scan(2)
        self.git.repo_id=99
        self.git.comments[0]["issue_url"]=f"{API}/repos/example/private/issues/1"
        with self.assertRaisesRegex(ProtocolError,"natural_comment_route"):
            self.scan(3)
        self.git.comments[0]=message(1,10,"spoof",user=3)
        with self.assertRaisesRegex(ProtocolError,"natural_object_identity_changed"):
            self.scan(4)
        self.assertEqual(self.comments(1)[0]["text"],"Проверим гипотезу?")
        self.assertIn("versions=4",self.store.status())

    def test_natural_05_older_surface_discovery_and_partial_window(self):
        self.git.comments.append(message(3,12,"Older PR"))
        self.scan()
        self.assertEqual(self.comments(3)[0]["surface_kind"],"pr")
        self.assertIn(f"/repos/{REPO}/issues/3",self.git.calls)
        # Two full pages of distinct observations; no claim of full history.
        def request(path):
            if "/issues/comments?" in path:
                page=int(path.rsplit("page=",1)[1])
                return [message(1,page*1000+i,"bounded") for i in range(PAGE_SIZE)],'<ignored>; rel="next"'
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(2)
        self.assertEqual(self.store.context(REPO,1)["scan_status"],"partial")
        self.assertTrue(self.store.context(REPO,1)["context_limited"])

    def test_natural_06_unstable_page_and_stop_no_partial_commit(self):
        self.git.more=True
        with self.assertRaisesRegex(ProtocolError,"natural_unstable_page"):
            self.scan()
        self.assertEqual(self.store.context(REPO,1)["observations"],[])
        self.git.more=False
        self.git.calls.clear()
        with self.assertRaisesRegex(ProtocolError,"natural_stopped"):
            self.scan(permitted=lambda:len(self.git.calls)<3)
        self.assertEqual(self.store.context(REPO,1)["observations"],[])
        self.assertIsNone(self.scan(admit=lambda fn:None))
        self.assertEqual(self.store.context(REPO,1)["observations"],[])
        self.scan(2)
        self.store.failure(REPO,3)
        self.assertEqual(self.store.context(REPO,1)["scan_status"],"failed")
        self.assertEqual(self.store.context(REPO,1)["last_success"],2)

    def test_natural_07_profile_and_scope_isolation(self):
        self.scan()
        with self.assertRaisesRegex(ProtocolError,"natural_state_identity"):
            NaturalStore(self.path,"silverwolf",ACCOUNTS,[REPO])
        narrow=NaturalStore(self.path,"ragna",ACCOUNTS,[OTHER])
        self.assertNotIn(REPO,narrow.status())
        with self.assertRaisesRegex(ProtocolError,"natural_repo_denied"):
            narrow.context(REPO,1)
        self.assertIsNone(narrow.context(OTHER,1)["last_success"])

    def test_factory_surface_discovery_is_bounded_and_read_only(self):
        from types import SimpleNamespace
        from collaboration_natural import factory_awareness
        self.git.comments[0].update(updated_at=LATER,body="Private body is not included")
        self.scan()
        calls=list(self.git.calls)
        snapshot=self.store.factory_surfaces(REPO,limit=1)
        self.assertEqual([x["number"] for x in snapshot["surfaces"]],[1])
        self.assertEqual(snapshot["surfaces"][0]["kind"],"issue")
        self.assertTrue(snapshot["context_limited"])
        self.assertFalse(snapshot["history_complete"])
        self.assertFalse(snapshot["publication_allowed"])
        self.assertEqual(snapshot["authority"],"none")
        self.assertNotIn("Private body",str(snapshot))
        host=SimpleNamespace(natural_collaboration=self.store)
        self.assertEqual(factory_awareness(host,REPO)["surfaces"][1]["kind"],"pr")
        self.assertIsNone(factory_awareness(host,"example/denied"))
        self.assertIsNone(factory_awareness(SimpleNamespace(),REPO))
        self.assertEqual(self.git.calls,calls)
        with self.assertRaisesRegex(ProtocolError,"natural_factory_limit"):
            self.store.factory_surfaces(REPO,limit=9)

    def test_factory_surfaces_restart_conflict_and_failed_scan(self):
        self.scan()
        self.git.issues[0]["title"]="Different title at same timestamp"
        self.scan(2)
        self.store=NaturalStore(self.path,"ragna",ACCOUNTS,[REPO,OTHER])
        self.store.failure(REPO,3)
        snapshot=self.store.factory_surfaces(REPO)
        one=next(x for x in snapshot["surfaces"] if x["number"]==1)
        self.assertEqual(one["revision_state"],"ambiguous")
        self.assertNotIn("title_excerpt",one)
        self.assertNotIn("state",one)
        self.assertEqual(snapshot["scan_status"],"failed")
        self.assertEqual(snapshot["last_success"],2)
        self.assertEqual(self.store.factory_surfaces(OTHER)["surfaces"],[])
        with self.assertRaisesRegex(ProtocolError,"natural_repo_denied"):
            self.store.factory_surfaces("example/denied")

    def test_factory_route_candidates_require_recent_native_scope(self):
        from types import SimpleNamespace
        from collaboration_natural import factory_route_candidates
        self.scan(100)
        workers=SimpleNamespace(factory_enabled=True,projects={"demo":REPO,"other":OTHER},
                                allowed=lambda host,alias,repo:alias=="demo")
        host=SimpleNamespace(natural_collaboration=self.store,
                             _gateway_runtime=SimpleNamespace(native_workers=workers))
        self.assertEqual(factory_route_candidates(host,now=101),
                         {REPO+"#1":(99,101),REPO+"#2":(99,102)})
        self.assertEqual(factory_route_candidates(host,now=1001),{})
        self.git.issues[0]["state"]="closed"
        self.git.issues[0]["updated_at"]=LATER
        self.scan(102)
        self.assertEqual(factory_route_candidates(host,now=103),{REPO+"#2":(99,102)})
        self.store.failure(REPO,104)
        self.assertEqual(factory_route_candidates(host,now=105),{})

    def test_native_mentions_observed_only_for_verified_peer_and_latest_revision(self):
        self.store.mention_login="kymuco"
        self.git.comments=[
            message(1,10,"@kymuco: Please review"),
            message(1,11,"@kymuco: spoof",user=3),
            message(1,12,"@kymuco: self",user=1),
            message(1,13,"> @kymuco quoted"),
            message(1,14,"`@kymuco` example"),
            message(1,15,"@kymuco-other not addressed"),
            message(1,16,"@kymuco/team not addressed"),
            message(1,17,"@kymuco <!-- agentrelay-v1:fake -->"),
            message(2,18,"@Kymuco review PR"),
        ]
        self.git.issues[0]["body"]="@kymuco: Issue discussion"
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(100)
        notes=self.store.factory_mentions(REPO)
        self.assertEqual({x["remote_id"] for x in notes},{10,18,101})
        self.assertTrue(all(x["authority"]=="none" and not x["dispatch_allowed"] for x in notes))
        self.assertTrue(all(x["sender"]=="silverwolf" and x["sender_account_id"]==2 for x in notes))
        self.assertTrue(all(x["recipient"]=="ragna" and x["repository_id"]==99 for x in notes))
        self.assertEqual(self.scan(101),0)
        self.assertEqual(self.store.factory_mentions(REPO),notes)
        self.store=NaturalStore(self.path,"ragna",ACCOUNTS,[REPO,OTHER])
        self.store.mention_login="kymuco"
        self.reader=NaturalReader(self.store,request)
        self.assertEqual(self.store.factory_mentions(REPO),notes)
        self.git.comments[0].update(body="Address removed",updated_at=LATER)
        self.scan(102)
        self.assertEqual({x["remote_id"] for x in self.store.factory_mentions(REPO)},{18,101})
        self.git.comments[-1]["body"]="@kymuco conflicting version"
        self.scan(103)
        self.assertEqual({x["remote_id"] for x in self.store.factory_mentions(REPO)},{101})
        self.store.failure(REPO,104)
        self.assertEqual(self.store.factory_mentions(REPO),[])

    def test_native_mentions_require_verified_login_scan(self):
        self.git.comments[0]["body"]="@kymuco: Review"
        self.scan()
        self.store.mention_login="kymuco"
        self.assertEqual(self.store.factory_mentions(REPO),[])
        with self.assertRaisesRegex(ProtocolError,"natural_mention_identity"):
            self.scan(2)
        self.assertEqual(self.store.factory_mentions(REPO),[])
        self.store.mention_login=None
        self.assertEqual(self.store.factory_mentions(REPO),[])

    def test_inline_review_observation_and_legacy_isolation(self):
        from types import SimpleNamespace
        from collaboration_natural import factory_awareness
        self.store.review_repositories=frozenset({REPO})
        self.store.mention_login="kymuco"
        review=dict(id=11,pull_request_url=f"{API}/repos/{REPO}/pulls/2",
                    url=f"{API}/repos/{REPO}/pulls/comments/11",path="runtime.py",
                    commit_id="a"*40,original_commit_id="b"*40,line=42,
                    original_line=39,side="RIGHT",body="@kymuco: check recovery",
                    user={"id":2},created_at=STAMP,updated_at=LATER)
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            if path.startswith(f"/repos/{REPO}/pulls/comments?"):
                return [deepcopy(review)],""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.assertEqual(self.scan(100),5)
        self.assertEqual(self.scan(101),0)
        # The review and an ordinary comment deliberately share a numeric ID.
        self.assertEqual([x["text"] for x in self.comments(2)],["Looks good"])
        self.assertFalse(any(x["object_kind"]=="review_comment"
                             for x in self.store.context(REPO,2)["observations"]))
        host=SimpleNamespace(natural_collaboration=self.store)
        view=factory_awareness(host,REPO)
        item,=view["inline_review_observations"]
        self.assertEqual((item["remote_id"],item["number"],item["actor"]),(11,2,"silverwolf"))
        self.assertEqual((item["path"],item["line"],item["original_line"]),("runtime.py",42,39))
        self.assertEqual(item["commit_sha"],"a"*40)
        self.assertEqual(item["original_commit_sha"],"b"*40)
        self.assertEqual(item["authority"],"none")
        self.assertFalse(item["current_anchor_verified"])
        self.assertFalse(item["dispatch_allowed"])
        note,=view["direct_mentions"]
        self.assertEqual((note["object_kind"],note["remote_id"],note["path"]),
                         ("review_comment",11,"runtime.py"))
        self.assertNotIn("inline_review_observations",factory_awareness(host,REPO,include_mentions=False))
        self.store=NaturalStore(self.path,"ragna",ACCOUNTS,[REPO,OTHER])
        self.assertEqual(self.store.factory_reviews(REPO),[])
        self.store.review_repositories=frozenset({REPO})
        self.assertEqual(self.store.factory_reviews(REPO),[item])

    def test_inline_review_identity_and_ambiguity_fail_closed(self):
        self.store.review_repositories=frozenset({REPO})
        review=dict(id=88,pull_request_url=f"{API}/repos/{REPO}/pulls/2",
                    url=f"{API}/repos/{REPO}/pulls/comments/88",path="runtime.py",
                    commit_id="a"*40,original_commit_id="b"*40,line=None,
                    original_line=39,side="LEFT",body="Outdated comment",
                    user={"id":2},created_at=STAMP,updated_at=STAMP)
        def request(path):
            if path.startswith(f"/repos/{REPO}/pulls/comments?"):
                return [deepcopy(review)],""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(100)
        item,=self.store.factory_reviews(REPO)
        self.assertIsNone(item["line"])
        self.assertFalse(item["current_anchor_verified"])
        review["body"]="Conflicting same timestamp"
        self.scan(101)
        item,=self.store.factory_reviews(REPO)
        self.assertEqual(item["body_state"],"ambiguous_revision")
        self.assertNotIn("text_excerpt",item)
        self.assertNotIn("path",item)
        review["pull_request_url"]=f"{API}/repos/{OTHER}/pulls/2"
        with self.assertRaisesRegex(ProtocolError,"natural_review_route"):
            self.scan(102)
        review["pull_request_url"]=f"{API}/repos/{REPO}/pulls/1"
        with self.assertRaisesRegex(ProtocolError,"natural_review_route"):
            self.scan(103)
        review["pull_request_url"]=f"{API}/repos/{REPO}/pulls/2"
        review["commit_id"]="not-a-commit"
        with self.assertRaisesRegex(ProtocolError,"natural_review_commit"):
            self.scan(104)
        self.store.failure(REPO,105)
        self.assertEqual(self.store.factory_reviews(REPO),[])


    def test_native_attention_cursor_observes_only_new_fresh_mentions(self):
        from datetime import datetime,timezone
        from github_work import has_new_attention
        from collaboration_natural import factory_attention
        from types import SimpleNamespace
        now=int(datetime.strptime(LATER,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        self.store.mention_login="kymuco"
        self.git.comments=[message(1,10,"@kymuco Old",user=2)]
        self.git.comments[0].update(updated_at=LATER)
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(now)
        host=SimpleNamespace(natural_collaboration=self.store)
        before=factory_attention(host,REPO,now=now)
        self.assertEqual(len(before["mentions"]),1)
        self.scan(now+1)
        self.assertFalse(has_new_attention(before,factory_attention(host,REPO,now=now+1)))
        self.git.comments.append(message(1,20,"@kymuco New request",user=2))
        self.git.comments[-1].update(updated_at=LATER)
        self.scan(now+2)
        after=factory_attention(host,REPO,now=now+2)
        self.assertTrue(has_new_attention(before,after))
        self.assertFalse(has_new_attention(after,after))
        self.assertFalse(has_new_attention(before,{**after,"repository_id":100}))
        self.assertIsNone(factory_attention(host,REPO,now=now+1000))
        self.store.failure(REPO,now+3)
        self.assertIsNone(factory_attention(host,REPO,now=now+3))


    def test_idle_attention_claim_persists_and_never_replays_after_uncertainty(self):
        from datetime import datetime,timezone
        now=int(datetime.strptime(LATER,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        self.store.mention_login="kymuco"
        self.git.comments=[message(1,10,"@kymuco Review",updated=LATER)]
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(now)
        event,=self.store.pending_idle_attention(REPO,now=now)
        self.assertTrue(self.store.claim_idle_attention(event,now=now))
        self.assertFalse(self.store.claim_idle_attention(event,now=now))
        self.store.settle_idle_attention(event,returned=False)
        reopened=NaturalStore(self.path,"ragna",ACCOUNTS,[REPO,OTHER])
        reopened.mention_login="kymuco"
        self.assertEqual(reopened.pending_idle_attention(REPO,now=now),[])
        self.assertFalse(reopened.claim_idle_attention(event,now=now))
        self.assertEqual(reopened.pending_idle_attention(REPO,now=now+1000),[])


    def test_project_awareness_is_opt_in_peer_scoped_and_not_surface_churn(self):
        from datetime import datetime,timezone
        now=int(datetime.strptime(LATER,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        self.store.mention_login="kymuco"
        self.git.comments=[message(1,10,"@kymuco review",updated=LATER),
                           message(1,11,"Useful design discussion",updated=LATER),
                           message(1,12,"My own response",user=1,updated=LATER),
                           message(1,13,"Unknown author",user=3,updated=LATER),
                           message(1,14,"@someoneelse review",updated=LATER),
                           message(1,15,"<!-- agentrelay-v1:fake -->",updated=LATER)]
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(now)
        direct=self.store.pending_idle_attention(REPO,now=now)
        self.assertEqual([x["remote_id"] for x in direct],[10])
        all_events=self.store.pending_idle_attention(REPO,now=now,project_events=True)
        self.assertEqual(all_events[0]["kind"],"direct_text_mention")
        self.assertEqual({x["remote_id"] for x in all_events},{10,11,101,102})
        discussion=next(x for x in all_events if x["remote_id"]==11)
        self.assertEqual(discussion["kind"],"project_discussion")
        self.assertFalse(self.store.claim_idle_attention(discussion,now=now))
        self.assertTrue(self.store.claim_idle_attention(direct[0],now=now))
        self.assertTrue(self.store.claim_idle_attention(discussion,now=now,project_events=True))
        self.git.issues[0].update(updated_at=LATER,title="Updated")
        self.scan(now+1)
        pending=self.store.pending_idle_attention(REPO,now=now+1,project_events=True)
        self.assertEqual([x["remote_id"] for x in pending],[102])
        self.assertEqual(pending[0]["kind"],"project_surface")
        self.assertEqual(pending[0]["surface_kind"],"pr")
        self.assertTrue(self.store.claim_idle_attention(pending[0],now=now+1,project_events=True))
        self.assertEqual(self.store.pending_idle_attention(REPO,now=now+1,project_events=True),[])

    def test_project_awareness_claimed_mentions_do_not_starve_pending_window(self):
        from datetime import datetime,timezone
        now=int(datetime.strptime(LATER,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        self.store.mention_login="kymuco"
        self.git.comments=[message(1,n,"@kymuco review "+str(n),updated=LATER) for n in range(10,22)]
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(now)
        seen=set()
        for _ in range(12):
            event=self.store.pending_idle_attention(REPO,now=now)[0]
            self.assertNotIn(event["remote_id"],seen)
            seen.add(event["remote_id"])
            self.assertTrue(self.store.claim_idle_attention(event,now=now))
        self.assertEqual(seen,set(range(10,22)))
        self.assertEqual(self.store.pending_idle_attention(REPO,now=now),[])


    def test_project_awareness_observes_inline_review_only_when_enabled(self):
        from datetime import datetime,timezone
        now=int(datetime.strptime(LATER,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        self.store.mention_login="kymuco"
        self.store.review_repositories=frozenset({REPO})
        self.git.comments=[]
        review=dict(id=80,pull_request_url=f"{API}/repos/{REPO}/pulls/2",
                    url=f"{API}/repos/{REPO}/pulls/comments/80",path="runtime.py",
                    commit_id="a"*40,original_commit_id="b"*40,line=42,
                    original_line=39,side="RIGHT",body="Consider recovery here",
                    user={"id":2},created_at=STAMP,updated_at=LATER)
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            if path.startswith(f"/repos/{REPO}/pulls/comments?"):
                return [deepcopy(review)],""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(now)
        self.assertEqual(self.store.pending_idle_attention(REPO,now=now),[])
        event,=[x for x in self.store.pending_idle_attention(REPO,now=now,project_events=True)
                if x["kind"]=="project_review"]
        self.assertEqual((event["remote_id"],event["path"],event["line"]),(80,"runtime.py",42))
        self.assertFalse(event["dispatch_allowed"])
        self.store.review_repositories=frozenset()
        self.assertFalse(self.store.claim_idle_attention(event,now=now,project_events=True))


    def test_peer_activity_distinguishes_authorship_from_runtime_state(self):
        from datetime import datetime,timezone
        now=int(datetime.strptime(LATER,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        self.store.mention_login="kymuco"
        self.git.issues.append(dict(issue(3),user={"id":1}))
        self.git.comments=[message(3,10,"I can review this",updated=LATER),
                           message(1,11,"Own comment",user=1,updated=LATER),
                           message(1,12,"Unmapped",user=3,updated=LATER)]
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(now)
        view=self.store.factory_peer_activity(REPO,now=now)
        peer,=view["peers"]
        self.assertEqual(peer["agent"],"silverwolf")
        self.assertEqual(peer["runtime_status"],"unknown")
        self.assertEqual({x["number"] for x in peer["open_surfaces"]},{1,2})
        self.assertEqual([x["number"] for x in peer["recent_contributions"]],[3])
        self.assertEqual(view["authority"],"none")
        self.assertFalse(view["dispatch_allowed"])
        # A new scan omits surface 2; do not silently reuse historical state.
        self.git.issues=[x for x in self.git.issues if x["number"]!=2]
        self.scan(now+1)
        peer,=self.store.factory_peer_activity(REPO,now=now+1)["peers"]
        self.assertEqual([x["number"] for x in peer["open_surfaces"]],[1])
        self.assertEqual(peer["runtime_status"],"unknown")
        stale=self.store.factory_peer_activity(REPO,now=now+1000)
        self.assertEqual(stale["scan_status"],"unavailable")
        self.assertFalse(stale["peers"][0]["open_surfaces"])
        self.store.failure(REPO,now+2)
        self.assertFalse(self.store.factory_peer_activity(REPO,now=now+2)["peers"][0]["recent_contributions"])

    def test_peer_activity_excludes_ambiguous_and_regressed_versions(self):
        from datetime import datetime,timezone
        now=int(datetime.strptime(LATER,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        self.store.mention_login="kymuco"
        old=deepcopy(self.git.issues[0])
        self.git.issues[0].update(title="Current",updated_at=LATER)
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(now)
        self.git.issues[0]["title"]="Conflict"
        self.scan(now+1)
        peer,=self.store.factory_peer_activity(REPO,now=now+1)["peers"]
        self.assertNotIn(1,[x["number"] for x in peer["open_surfaces"]])
        self.git.issues[0]=old
        self.scan(now+2)
        peer,=self.store.factory_peer_activity(REPO,now=now+2)["peers"]
        self.assertNotIn(1,[x["number"] for x in peer["open_surfaces"]])


    def test_proactive_offer_claim_requires_current_open_surface_and_never_replays(self):
        from datetime import datetime,timezone
        now=int(datetime.strptime(LATER,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        self.store.mention_login="kymuco"
        self.git.comments=[message(1,10,"Ordinary discussion",updated=LATER)]
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(now)
        events=self.store.pending_idle_attention(REPO,now=now,project_events=True)
        issue_event=next(x for x in events if x["remote_id"]==101)
        pr_event=next(x for x in events if x["remote_id"]==102)
        comment_event=next(x for x in events if x["remote_id"]==10)
        self.assertFalse(self.store.claim_idle_attention(comment_event,now=now,
            project_events=True,proactive_offer=True))
        self.assertFalse(self.store.claim_idle_attention(issue_event,now=now,proactive_offer=True))
        self.assertTrue(self.store.claim_idle_attention(issue_event,now=now,
            project_events=True,proactive_offer=True))
        self.store.settle_idle_attention(issue_event,returned=False)
        restored=NaturalStore(self.path,"ragna",ACCOUNTS,[REPO,OTHER])
        restored.mention_login="kymuco"
        self.assertFalse(restored.claim_idle_attention(issue_event,now=now,
            project_events=True,proactive_offer=True))
        self.git.issues=[self.git.issues[0]]
        self.scan(now+1)
        self.assertFalse(self.store.claim_idle_attention(pr_event,now=now+1,
            project_events=True,proactive_offer=True))

    def test_proactive_offer_rejects_closed_or_changed_surface(self):
        from datetime import datetime,timezone
        now=int(datetime.strptime(LATER,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        self.store.mention_login="kymuco"
        self.git.comments=[]
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(now)
        event=next(x for x in self.store.pending_idle_attention(REPO,now=now,project_events=True)
                   if x["remote_id"]==101)
        self.git.issues[0].update(state="closed",updated_at=LATER)
        self.scan(now+1)
        self.assertFalse(self.store.claim_idle_attention(event,now=now+1,
            project_events=True,proactive_offer=True))


    def test_agreement_assessment_requires_bilateral_current_evidence(self):
        from datetime import datetime,timezone
        now=int(datetime.strptime(LATER,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        self.store.mention_login="kymuco"
        self.git.comments=[message(1,10,"I can write the tests",user=1,updated=LATER),
                           message(1,11,"@kymuco Yes, tests for you, implementation for me",updated=LATER)]
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(now)
        context=self.store.agreement_context(REPO,1,"silverwolf",now=now)
        self.assertEqual({x["actor"] for x in context["comments"]},{"ragna","silverwolf"})
        self.assertFalse(context["history_complete"])
        proposal=dict(goal="Recovery feature",responsibilities={"ragna":"Tests","silverwolf":"Implementation"},
                      evidence=[10,11])
        self.assertFalse(self.store.record_agreement_assessment(context,{**proposal,"evidence":[10,99]},now=now))
        self.assertFalse(self.store.record_agreement_assessment(context,{**proposal,"evidence":[10,10]},now=now))
        self.assertTrue(self.store.record_agreement_assessment(context,proposal,now=now))
        self.assertFalse(self.store.record_agreement_assessment(context,proposal,now=now))
        restored=NaturalStore(self.path,"ragna",ACCOUNTS,[REPO,OTHER])
        restored.mention_login="kymuco"
        item,=restored.factory_agreement_assessments(REPO,now=now)
        self.assertEqual(item["status"],"model_assessment")
        self.assertEqual(item["authority"],"none")
        self.assertFalse(item["dispatch_allowed"])
        self.assertEqual(item["responsibilities"],proposal["responsibilities"])
        self.assertEqual(restored.factory_agreement_assessments(REPO,now=now+1000),[])
        self.git.comments.append(message(1,12,"Actually wait",updated=LATER))
        self.scan(now+1)
        self.assertEqual(restored.factory_agreement_assessments(REPO,now=now+1),[])
        self.assertFalse(restored.record_agreement_assessment(context,proposal,now=now+1))
        self.git.comments.pop()
        self.scan(now+2)
        self.assertEqual(restored.factory_agreement_assessments(REPO,now=now+2),[])
        self.assertFalse(restored.record_agreement_assessment(context,proposal,now=now+2))

    def test_standing_agreement_attempt_survives_handled_mention_and_restart(self):
        from datetime import datetime,timezone
        from factory_contribution import ContributionGrant
        now=int(datetime.strptime(LATER,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        self.store.mention_login="kymuco"
        grant=ContributionGrant("demo",REPO,99,"ragna",1,"silverwolf",2,
                                "kymuco","Improve recovery tests")
        self.git.comments=[message(1,11,"@kymuco I propose tests for you, code for me",updated=LATER)]
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(now)
        self.assertEqual(self.store.pending_agreement_attempts(grant,now=now),[])
        event,=self.store.pending_idle_attention(REPO,now=now)
        self.assertTrue(self.store.claim_idle_attention(event,now=now))
        self.store.settle_idle_attention(event,returned=True)
        # The actual reply arrives in a subsequent scan. The handled incoming
        # mention must not be replayed, but the new bilateral context can be assessed.
        self.git.comments.append(message(1,12,"@0xsilverwolf Agreed: tests for me, code for you",
                                         user=1,updated=LATER))
        self.scan(now+1)
        self.assertEqual(self.store.pending_idle_attention(REPO,now=now+1),[])
        context,=self.store.pending_agreement_attempts(grant,now=now+1)
        self.assertTrue(self.store.claim_agreement_attempt(grant,context,now=now+1))
        self.assertFalse(self.store.claim_agreement_attempt(grant,context,now=now+1))
        self.assertTrue(self.store.agreement_attempt_current(grant,context,now=now+1))
        self.store.settle_agreement_attempt(context,returned=False)
        restored=NaturalStore(self.path,"ragna",ACCOUNTS,[REPO,OTHER])
        restored.mention_login="kymuco"
        self.assertEqual(restored.pending_agreement_attempts(grant,now=now+1),[])
        self.assertFalse(restored.agreement_attempt_current(grant,context,now=now+1))
        self.git.comments.append(message(1,13,"@kymuco Confirmed, the split is final",updated=LATER))
        self.scan(now+2)
        newer,=restored.pending_agreement_attempts(grant,now=now+2)
        self.assertNotEqual(newer,context)
        self.assertFalse(restored.claim_agreement_attempt(grant,context,now=now+2))
        self.assertTrue(restored.claim_agreement_attempt(grant,newer,now=now+2))
        self.git.comments.append(message(1,14,"Third-party objection",user=3,updated=LATER))
        self.scan(now+3)
        self.assertFalse(restored.agreement_attempt_current(grant,newer,now=now+3))
        self.assertEqual(restored.pending_agreement_attempts(grant,now=now+3),[])

    def test_agreement_context_rejects_one_sided_or_ambiguous_discussion(self):
        from datetime import datetime,timezone
        now=int(datetime.strptime(LATER,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        self.store.mention_login="kymuco"
        self.git.comments=[message(1,10,"Offer",user=1,updated=LATER)]
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(now)
        self.assertIsNone(self.store.agreement_context(REPO,1,"silverwolf",now=now))
        self.git.comments.append(message(1,11,"Acceptance",updated=LATER))
        self.scan(now+1)
        self.assertIsNotNone(self.store.agreement_context(REPO,1,"silverwolf",now=now+1))
        self.git.comments.append(message(1,12,"Third-party objection",user=3,updated=LATER))
        self.scan(now+2)
        self.assertIsNone(self.store.agreement_context(REPO,1,"silverwolf",now=now+2))
        self.git.comments.pop()
        self.git.comments[1]["body"]="Not accepted"
        self.scan(now+2)
        self.assertIsNone(self.store.agreement_context(REPO,1,"silverwolf",now=now+2))


    def test_factory_contribution_is_current_one_shot_and_non_authoritative(self):
        from datetime import datetime,timezone
        now=int(datetime.strptime(LATER,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        self.store.mention_login="kymuco"
        self.git.comments=[message(1,10,"I can write the tests",user=1,updated=LATER),
                           message(1,11,"@kymuco Yes, tests for you, implementation for me",updated=LATER)]
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(now)
        context=self.store.agreement_context(REPO,1,"silverwolf",now=now)
        proposal=dict(goal="Recovery feature",responsibilities={"ragna":"Tests","silverwolf":"Implementation"},
                      evidence=[10,11])
        binding=dict(work_id=1,branch="agentrelay/bot-5/"+"a"*32,
                     proposal_id="b"*64,request_sha256="c"*64,generation=0)
        self.assertIsNone(self.store.reserve_factory_contribution(REPO,"issue",1,binding,now=now))
        self.assertTrue(self.store.record_agreement_assessment(context,proposal,now=now))
        self.assertIsNone(self.store.reserve_factory_contribution(REPO,"pr",1,binding,now=now))
        candidates=self.store.unclaimed_factory_contributions(REPO,"silverwolf",99,now=now)
        self.assertEqual(len(candidates),1)
        self.assertEqual(candidates[0]["kind"],"issue")
        self.assertEqual(self.store.unclaimed_factory_contributions(REPO,"silverwolf",100,now=now),[])
        self.assertIsNone(self.store.reserve_factory_contribution(REPO,"issue",1,binding,
            now=now,expected_context="0"*64))
        item=self.store.reserve_factory_contribution(REPO,"issue",1,binding,
            now=now,expected_context=candidates[0]["assessment"]["context_sha256"])
        self.assertIsNotNone(item)
        self.assertFalse(item["dispatch_allowed"])
        self.assertEqual(item["authority"],"none")
        self.assertEqual(item["binding"],binding)
        self.assertTrue(self.store.factory_contribution_current(item,now=now))
        restored=NaturalStore(self.path,"ragna",ACCOUNTS,[REPO,OTHER])
        restored.mention_login="kymuco"
        self.assertIsNone(restored.reserve_factory_contribution(REPO,"issue",1,
            {**binding,"work_id":2},now=now))
        self.assertTrue(restored.factory_contribution_current(item,now=now))
        self.assertEqual(restored.unclaimed_factory_contributions(REPO,"silverwolf",99,now=now),[])
        self.assertFalse(restored.factory_contribution_current(item,now=now+901))
        self.git.comments.append(message(1,12,"Actually wait",updated=LATER))
        self.scan(now+1)
        self.assertFalse(restored.factory_contribution_current(item,now=now+1))
        changed=self.store.agreement_context(REPO,1,"silverwolf",now=now+1)
        self.assertTrue(self.store.record_agreement_assessment(changed,proposal,now=now+1))
        self.assertIsNone(restored.reserve_factory_contribution(REPO,"issue",1,binding,now=now+1))


    def test_initiative_publication_reconciliation_and_existing_agreement_route(self):
        from datetime import datetime,timezone
        from factory_contribution import ContributionGrant
        from factory_project_initiative import INTERVAL,eligible,proposal
        grant=ContributionGrant("native",REPO,99,"ragna",1,"silverwolf",2,
                                "kymuco","Improve recovery")
        self.store.mention_login="kymuco"
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        now=int(datetime.strptime(STAMP,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        self.scan(now)
        head=("refs/heads/main","a"*40)
        value=dict(summary="Potential regression gap",priorities=[
            dict(category="verification",objective="Check recovery tests",reason="Potential gap",
                 evidence=["default_head"],next_check="Inspect existing tests")])
        snap=self.store.project_agenda_snapshot(grant,*head,now=now)
        item=self.store.reserve_project_agenda(grant,snap,0,now=now)
        self.assertTrue(self.store.settle_project_agenda(grant,item,value,now=now))
        self.assertIsNone(self.store.reserve_initiative(grant,(head[0],"b"*40),0,now=now))
        plan=self.store.reserve_initiative(grant,head,0,now=now)
        self.assertIsNotNone(plan)
        self.assertFalse(plan["dispatch_allowed"])
        self.assertIsNone(self.store.reserve_initiative(grant,head,0,now=now))
        draft=dict(decision="propose",priority_index=0,title="Recovery regression coverage",
                   objective="Investigate a missing recovery regression case.",
                   criteria=["Identify a reproducible scenario","Add a focused regression test"])
        self.assertIsNone(proposal(dict(draft,title="@someone"),value))
        self.assertIsNone(proposal(dict(draft,priority_index=True),value))
        drafted=self.store.advance_initiative(grant,plan,"drafted",now=now,value=draft)
        self.assertIsNotNone(drafted)
        published=self.store.advance_initiative(grant,drafted,"publication_reserved_unknown",now=now)
        self.assertIsNotNone(published)
        self.assertIn("/commit/"+head[1],published["body"])
        self.assertIsNone(self.store.advance_initiative(grant,drafted,"publication_reserved_unknown",now=now))
        self.assertFalse(eligible(published,now+2*INTERVAL))
        restored=NaturalStore(self.path,"ragna",ACCOUNTS,[REPO,OTHER])
        restored.mention_login="kymuco"
        self.assertEqual(restored.initiative_record(grant),published)
        self.assertIsNone(restored.observe_initiative(grant,published,now=now))
        row=issue(4)
        row.update(title=published["title"],body=published["body"],updated_at=LATER)
        self.git.issues.append(row)
        self.scan(now+60)
        # Exact text from a peer account is not our publication.
        self.assertIsNone(restored.observe_initiative(grant,published,now=now+60))
        self.git.issues.pop()
        own=issue(5)
        own.update(user={"id":1},title=published["title"],body=published["body"],updated_at=LATER)
        self.git.issues.append(own)
        self.scan(now+61)
        observed=restored.observe_initiative(grant,published,now=now+61)
        self.assertEqual(observed["phase"],"observed_open")
        self.assertEqual(observed["issue"]["number"],5)
        self.assertIsNone(restored.agreement_context(REPO,5,"silverwolf",now=now+61))
        self.assertEqual(restored.unclaimed_factory_contributions(REPO,"silverwolf",99,now=now+61),[])
        self.git.comments.extend([
            message(5,25,"I can implement the recovery fix.",user=2,updated=LATER),
            message(5,26,"Agreed. I will cover regression tests.",user=1,updated=LATER)])
        self.scan(now+62)
        context=restored.agreement_context(REPO,5,"silverwolf",now=now+62)
        self.assertIsNotNone(context)
        self.assertTrue(restored.record_agreement_assessment(context,
            dict(goal="Recovery regression",responsibilities={"ragna":"Tests","silverwolf":"Fix"},
                 evidence=[25,26]),now=now+62))
        candidates=restored.unclaimed_factory_contributions(REPO,"silverwolf",99,now=now+62)
        self.assertEqual(candidates[0]["assessment"]["number"],5)
        self.assertFalse(candidates[0]["assessment"]["dispatch_allowed"])
        self.assertFalse(eligible(observed,now+INTERVAL))
        own.update(state="closed",updated_at="2026-12-04T00:02:00Z")
        self.scan(now+120)
        closed=restored.observe_initiative(grant,observed,now=now+120)
        self.assertEqual(closed["phase"],"observed_closed")
        self.assertFalse(eligible(closed,now+120))
        later=now+INTERVAL
        self.scan(later)
        snap=restored.project_agenda_snapshot(grant,*head,now=later)
        agenda=restored.reserve_project_agenda(grant,snap,0,now=later)
        self.assertTrue(restored.settle_project_agenda(grant,agenda,value,now=later))
        own.update(state="open",updated_at="2026-12-05T00:00:01Z")
        self.scan(later+1)
        self.assertIsNone(restored.reserve_initiative(grant,head,0,now=later+1))
        reopened=restored.observe_initiative(grant,closed,now=later+1)
        self.assertEqual(reopened["phase"],"observed_open")

    def test_project_agenda_persists_cooldown_evidence_and_last_success(self):
        from dataclasses import replace
        from factory_contribution import ContributionGrant
        from factory_project_ownership import INTERVAL,agenda
        grant=ContributionGrant("native",REPO,99,"ragna",1,"silverwolf",2,
                                "kymuco","Improve recovery")
        self.store.mention_login="kymuco"
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(100)
        head=("refs/heads/main","a"*40)
        snapshot=self.store.project_agenda_snapshot(grant,*head,now=100)
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot["default_sha"],head[1])
        self.assertFalse(snapshot["dispatch_allowed"])
        self.assertFalse(snapshot["history_complete"])
        self.assertIsNone(self.store.project_agenda_snapshot(replace(grant,repository_id=98),
            *head,now=100))
        self.assertIsNone(self.store.project_agenda_snapshot(grant,*head,now=1001))
        priority=dict(category="verification",objective="Check recovery tests",
                      reason="Potential gap",evidence=["default_head"],next_check="Inspect tests")
        value=dict(summary="Proposed verification",priorities=[priority])
        self.assertIsNone(agenda(dict(value,priorities=[dict(priority,evidence=["invented"])]),snapshot))
        self.assertIsNone(agenda(dict(value,priorities=[priority,priority]),snapshot))
        item=self.store.reserve_project_agenda(grant,snapshot,0,now=100)
        self.assertIsNotNone(item)
        self.assertIsNone(self.store.reserve_project_agenda(grant,snapshot,0,now=100))
        restored=NaturalStore(self.path,"ragna",ACCOUNTS,[REPO,OTHER])
        restored.mention_login="kymuco"
        self.assertEqual(restored.project_agenda_record(grant),item)
        self.scan(101)
        self.assertTrue(restored.project_agenda_current(grant,item,now=101))
        self.assertTrue(restored.settle_project_agenda(grant,item,value,now=101))
        self.assertFalse(restored.settle_project_agenda(grant,item,value,now=101))
        history=restored.project_agenda_history(grant)
        self.assertEqual(history["agenda"],value)
        self.assertFalse(history["current"])
        changed=replace(grant,goal="New scope")
        self.assertIsNone(restored.project_agenda_history(changed))
        changed_snapshot=restored.project_agenda_snapshot(changed,*head,now=101)
        self.assertIsNone(restored.reserve_project_agenda(changed,changed_snapshot,1,now=101))
        now=100+INTERVAL
        self.scan(now)
        snapshot=restored.project_agenda_snapshot(grant,*head,now=now)
        next_item=restored.reserve_project_agenda(grant,snapshot,1,now=now)
        self.assertEqual(next_item["last_agenda"],history)
        self.git.issues[0].update(title="Changed issue",updated_at=LATER)
        self.scan(now+1)
        self.assertFalse(restored.project_agenda_current(grant,next_item,now=now+1))
        self.assertFalse(restored.settle_project_agenda(grant,next_item,value,now=now+1))
        self.assertEqual(restored.project_agenda_history(grant),history)
        current=restored.project_agenda_snapshot(grant,*head,now=now+1)
        self.assertIsNone(restored.reserve_project_agenda(grant,current,1,now=now+1))

    def test_result_exchange_keeps_original_agreement_and_fences_changed_peer_evidence(self):
        self._collective_round_fixture(repair=False)

    def test_collective_repair_reopens_independent_assessments_in_two_stores(self):
        self._collective_round_fixture(repair=True)

    def _collective_round_fixture(self,*,repair):
        from datetime import datetime,timezone
        from factory_result_exchange import agreement_url,verified_result,result_links
        now=int(datetime.strptime(LATER,"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        self.store.mention_login="kymuco"
        self.git.comments=[message(1,10,"I can write tests",user=1,updated=LATER),
                           message(1,11,"@kymuco agreed; I implement",updated=LATER)]
        def request(path):
            if path=="/user":
                return {"id":1,"login":"kymuco"},""
            return self.git.request(path)
        self.reader=NaturalReader(self.store,request)
        self.scan(now)
        context=self.store.agreement_context(REPO,1,"silverwolf",now=now)
        self.assertTrue(self.store.record_agreement_assessment(context,
            dict(goal="Recovery",responsibilities={"ragna":"Tests","silverwolf":"Code"},
                 evidence=[10,11]),now=now))
        left="agentrelay/bot-5/"+"a"*32
        right="agentrelay/bot-6/"+"b"*32
        sha_left,sha_right="c"*40,"d"*40
        def ci(sha,status="passed"):
            return dict(commit_sha=sha,status=status,run_count=1,run_ids=[42],
                        observed_at="2026-12-04T00:01:00+00:00")
        binding=dict(work_id=1,branch=left,proposal_id="b"*64,
                     request_sha256="c"*64,generation=0)
        reservation=self.store.reserve_factory_contribution(REPO,"issue",1,binding,now=now)
        local=verified_result(REPO,left,sha_left,ci(sha_left))
        from factory_contribution import ContributionGrant
        standing=ContributionGrant("native",REPO,99,"ragna",1,"silverwolf",2,
                                  "kymuco","Improve recovery")
        grant=standing.digest
        self.assertIsNotNone(self.store.reserve_result_publication(reservation,local,grant,now=now))
        self.assertIsNone(self.store.reserve_result_publication(reservation,local,grant,now=now))
        self.assertEqual(self.store.result_candidates(REPO,"silverwolf",99,grant,now=now),[])
        url=agreement_url(REPO,"issue",1)
        body=f"Implementation is ready.\n{url}\nhttps://github.com/{REPO}/tree/{right}\nhttps://github.com/{REPO}/commit/{sha_right}"
        self.assertIsNone(result_links(REPO,body+" https://github.com/"+REPO+"/commit/"+"f"*40,url))
        announcement=issue(3)
        announcement.update(body=body,updated_at=LATER)
        self.git.issues.append(announcement)
        self.scan(now+1)
        self.assertTrue(self.store.factory_contribution_current(reservation,now=now+1))
        self.assertEqual(self.store.result_candidates(REPO,"silverwolf",99,"f"*64,now=now+1),[])
        pair,=self.store.result_candidates(REPO,"silverwolf",99,grant,now=now+1)
        self.assertEqual(pair["peer_claim"]["commit_sha"],sha_right)
        self.assertIsNone(self.store.reserve_result_review(pair,ci(sha_left),ci(sha_right,"failed"),now=now+1))
        self.assertIsNone(self.store.reserve_result_review(pair,ci(sha_right),ci(sha_right),now=now+1))
        duplicate=issue(4)
        duplicate.update(body=body,updated_at=LATER)
        self.git.issues.append(duplicate)
        self.scan(now+2)
        self.assertEqual(self.store.result_candidates(REPO,"silverwolf",99,grant,now=now+2),[])
        self.git.issues.pop()
        self.scan(now+3)
        evidence=self.store.reserve_result_review(pair,ci(sha_left),ci(sha_right),now=now+3)
        self.assertIsNotNone(evidence)
        self.assertFalse(evidence["dispatch_allowed"])
        restored=NaturalStore(self.path,"ragna",ACCOUNTS,[REPO,OTHER])
        restored.mention_login="kymuco"
        self.assertTrue(restored.result_review_current(evidence,now=now+3))
        self.assertEqual(restored.result_candidates(REPO,"silverwolf",99,grant,now=now+3),[])
        self.assertIsNone(restored.reserve_result_review(pair,ci(sha_left),ci(sha_right),now=now+3))
        self.assertEqual(restored.integration_candidates(standing,now=now+3),[])
        self.assertTrue(restored.settle_result_review(evidence,"Compare and combine",))
        candidate,=restored.integration_candidates(standing,now=now+3)
        self.assertIsNone(candidate["integration"])
        from dataclasses import replace
        self.assertEqual(restored.integration_candidates(replace(standing,
            agent="silverwolf",account_id=2,peer="ragna",peer_account_id=1),now=now+3),[])
        item=restored.reserve_integration(candidate["review"],standing,5,0,now=now+3)
        self.assertIsNotNone(item)
        self.assertEqual(item["plan"]["parents"],[sha_left,sha_right])
        self.assertEqual(item["phase"],"reserved_unknown")
        self.assertIsNone(restored.reserve_integration(candidate["review"],standing,5,0,now=now+3))
        self.assertEqual(restored.integration_candidates(standing,now=now+3),[])
        sha="e"*40
        wrong=dict(sha=sha,tree="f"*40,parents=[sha_left])
        self.assertIsNone(restored.advance_integration(item,"submitted",now=now+3,identity=wrong))
        merged=dict(wrong,parents=[sha_left,sha_right])
        submitted=restored.advance_integration(item,"submitted",now=now+3,identity=merged)
        self.assertIsNotNone(submitted)
        self.assertIsNone(restored.advance_integration(submitted,"verified",now=now+3,ci=ci(sha,"pending")))
        self.assertIsNone(restored.advance_integration(submitted,"verified",now=now+3,ci=ci(sha_left)))
        again=NaturalStore(self.path,"ragna",ACCOUNTS,[REPO,OTHER])
        again.mention_login="kymuco"
        self.assertEqual(again.integration_candidates(standing,now=now+3)[0]["integration"],submitted)
        verified=again.advance_integration(submitted,"verified",now=now+3,ci=ci(sha))
        self.assertIsNotNone(verified)
        notice=again.advance_integration(verified,"notification_reserved_unknown",now=now+3)
        self.assertIsNotNone(notice)
        self.assertIsNone(again.advance_integration(verified,"notification_reserved_unknown",now=now+3))
        self.assertEqual(again.integration_candidates(standing,now=now+3),[])
        from factory_collective_decisions import ballot_body,decision,assessment,parse_ballot
        # A second Host has its own result reservation and compatibility review.
        peer_grant=replace(standing,agent="silverwolf",account_id=2,peer="ragna",
                           peer_account_id=1,github_login="wolf")
        peer_store=NaturalStore(Path(self.tmp.name)/"peer.sqlite","silverwolf",ACCOUNTS,[REPO,OTHER])
        peer_store.mention_login="wolf"
        def peer_request(path):
            if path=="/user":
                return {"id":2,"login":"wolf"},""
            return self.git.request(path)
        peer_reader=NaturalReader(peer_store,peer_request)
        local_announcement=issue(5)
        local_announcement.update(user={"id":1},body=f"Tests ready.\n{url}\nhttps://github.com/{REPO}/tree/{left}\nhttps://github.com/{REPO}/commit/{sha_left}",updated_at=LATER)
        self.git.issues.append(local_announcement)
        peer_reader.scan(REPO,now=now+4)
        peer_context=peer_store.agreement_context(REPO,1,"ragna",now=now+4)
        self.assertTrue(peer_store.record_agreement_assessment(peer_context,
            dict(goal="Recovery",responsibilities={"ragna":"Tests","silverwolf":"Code"},
                evidence=[10,11]),now=now+4))
        peer_reservation=peer_store.reserve_factory_contribution(REPO,"issue",1,
            dict(binding,branch=right),now=now+4)
        self.assertIsNotNone(peer_reservation)
        self.assertIsNotNone(peer_store.reserve_result_publication(peer_reservation,
            verified_result(REPO,right,sha_right,ci(sha_right)),peer_grant.digest,now=now+4))
        peer_pair,=peer_store.result_candidates(REPO,"ragna",99,peer_grant.digest,now=now+4)
        peer_review=peer_store.reserve_result_review(peer_pair,ci(sha_right),ci(sha_left),now=now+4)
        self.assertTrue(peer_store.settle_result_review(peer_review,"Independent peer review"))
        handoff=issue(6)
        handoff.update(user={"id":1},body="\n".join(["Integration candidate for review.",url,
            f"https://github.com/{REPO}/tree/{notice['plan']['branch']}",
            *[f"https://github.com/{REPO}/commit/{s}" for s in (sha,sha_left,sha_right)]]),
            updated_at=LATER)
        self.git.issues.append(handoff)
        self.scan(now+5)
        peer_reader.scan(REPO,now=now+5)
        local_context,=again.collective_candidates(standing,now=now+5)
        remote_context,=peer_store.collective_candidates(peer_grant,now=now+5)
        self.assertEqual(local_context["candidate"],remote_context["candidate"])
        self.assertTrue(again.collective_thread(REPO,6,(standing,),now=now+5))
        self.assertFalse(again.collective_thread(REPO,3,(standing,),now=now+5))
        value=dict(verdict="accept",reason="Tests and implementation preserved.")
        other_value=dict(verdict="accept",reason="Both changes verified.")
        self.assertIsNone(assessment(dict(verdict=[],reason="wrong")))
        self.assertIsNone(parse_ballot(REPO,sha,ballot_body(REPO,sha_left,value)))
        self.assertEqual(decision(1,2,{1:value},value),"awaiting_votes")
        self.assertEqual(decision(1,2,{1:value,2:dict(verdict="revise",reason="Missing test")},value),
                         "changes_requested")
        self.assertEqual(decision(1,2,{1:value,2:other_value},None),"awaiting_votes")
        own=again.reserve_collective_assessment(standing,local_context,merged,ci(sha),0,now=now+5)
        remote=peer_store.reserve_collective_assessment(peer_grant,remote_context,merged,ci(sha),0,now=now+5)
        self.assertIsNotNone(own)
        self.assertIsNotNone(remote)
        self.assertIsNone(again.reserve_collective_assessment(standing,local_context,merged,ci(sha),0,now=now+5))
        own=again.advance_collective(standing,local_context,own,"assessed",now=now+5,value=value)
        if repair:
            other_value=dict(verdict="revise",reason="Missing regression test.")
        remote=peer_store.advance_collective(peer_grant,remote_context,remote,"assessed",now=now+5,value=other_value)
        own=again.advance_collective(standing,local_context,own,"publication_reserved_unknown",now=now+5)
        remote=peer_store.advance_collective(peer_grant,remote_context,remote,"publication_reserved_unknown",now=now+5)
        self.assertIsNotNone(own)
        self.assertIsNotNone(remote)
        self.git.comments.append(message(6,20,ballot_body(REPO,sha,value),user=1,updated=LATER))
        self.git.issues[-1]["updated_at"]="2026-12-04T00:01:06Z"
        self.scan(now+6)
        local_context,=again.collective_candidates(standing,now=now+6)
        observation=again.observe_collective_decision(standing,local_context,own,merged,ci(sha),now=now+6)
        self.assertEqual(observation["status"],"awaiting_votes")
        own=again.collective_record(standing,local_context)
        self.assertEqual(again.revision_candidates(standing,now=now+6),[])
        self.git.comments.append(message(6,21,ballot_body(REPO,sha,other_value),user=2,updated=LATER))
        self.git.issues[-1]["updated_at"]="2026-12-04T00:01:07Z"
        self.scan(now+7)
        peer_reader.scan(REPO,now=now+7)
        local_context,=again.collective_candidates(standing,now=now+7)
        remote_context,=peer_store.collective_candidates(peer_grant,now=now+7)
        for store,g,c,r in ((again,standing,local_context,own),
                            (peer_store,peer_grant,remote_context,remote)):
            observation=store.observe_collective_decision(g,c,r,merged,ci(sha),now=now+7)
            self.assertEqual(observation["status"],"changes_requested" if repair else "accepted_observed")
            self.assertFalse(observation["merge_allowed"])
            self.assertFalse(store.collective_history(REPO)[0]["current"])
        if repair:
            from factory_collective_revision import revision_suffix
            self.assertEqual(peer_store.revision_candidates(peer_grant,now=now+7),[])
            request,=again.revision_candidates(standing,now=now+7)
            self.assertEqual(revision_suffix(standing,request["basis"]),
                             revision_suffix(peer_grant,request["basis"]))
            self.assertIsNone(again.reserve_repair(standing,request["context"],request["basis"],
                5,1,now=now+7))
            fix=again.reserve_repair(standing,request["context"],request["basis"],5,0,now=now+7)
            self.assertIsNotNone(fix)
            self.assertEqual(fix["plan"]["parents"],[sha])
            self.assertEqual(again.revision_candidates(standing,now=now+7),[])
            new_sha="9"*40
            new_identity=dict(sha=new_sha,tree="8"*40,parents=[sha])
            self.assertIsNone(again.advance_repair(standing,fix,"submitted",now=now+7,
                identity=dict(new_identity,parents=[sha_left,sha_right])))
            fix=again.advance_repair(standing,fix,"submitted",now=now+7,identity=new_identity)
            self.assertIsNotNone(fix)
            self.assertIsNone(again.advance_repair(standing,fix,"verified",now=now+7,ci=ci(sha)))
            self.assertIsNone(again.advance_repair(standing,fix,"verified",now=now+7,ci=ci(new_sha,"pending")))
            restart=NaturalStore(self.path,"ragna",ACCOUNTS,[REPO,OTHER])
            restart.mention_login="kymuco"
            self.assertEqual(restart.revision_candidates(standing,now=now+7)[0]["repair"],fix)
            fix=restart.advance_repair(standing,fix,"verified",now=now+7,ci=ci(new_sha))
            fix=restart.advance_repair(standing,fix,"notification_reserved_unknown",now=now+7)
            self.assertIsNotNone(fix)
            new_issue=issue(7)
            new_issue.update(user={"id":1},body="\n".join(["Revised candidate.",url,
                f"https://github.com/{REPO}/issues/6",
                f"https://github.com/{REPO}/tree/{fix['plan']['branch']}",
                *[f"https://github.com/{REPO}/commit/{s}" for s in (new_sha,sha,sha_left,sha_right)]]),
                updated_at=LATER)
            self.git.issues.append(new_issue)
            self.scan(now+8)
            peer_reader.scan(REPO,now=now+8)
            self.assertEqual(len(restart.collective_candidates(standing,now=now+8)),1)
            c1,old1=restart.collective_candidates(standing,now=now+8,revisions=True)
            c2,old2=peer_store.collective_candidates(peer_grant,now=now+8,revisions=True)
            self.assertEqual(c1["candidate"],c2["candidate"])
            self.assertEqual(c1["candidate"]["commit_sha"],new_sha)
            self.assertEqual(c1["ballots"],{})
            self.assertEqual(c2["ballots"],{})
            self.assertIsNone(restart.collective_record(standing,c1))
            self.assertIsNotNone(restart.collective_record(standing,old1))
            self.assertEqual(restart.revision_candidates(standing,now=now+8),[])
            self.assertTrue(restart.collective_thread(REPO,7,(standing,),now=now+8))
            for store,g,c in ((restart,standing,c1),(peer_store,peer_grant,c2)):
                self.assertIsNone(store.reserve_collective_assessment(g,c,merged,ci(sha),0,now=now+8))
                item=store.reserve_collective_assessment(g,c,new_identity,ci(new_sha),0,now=now+8)
                self.assertIsNotNone(item)
                item=store.advance_collective(g,c,item,"assessed",now=now+8,value=value)
                item=store.advance_collective(g,c,item,"publication_reserved_unknown",now=now+8)
                self.assertIsNotNone(item)
            self.git.comments.extend([message(7,22,ballot_body(REPO,new_sha,value),user=1,updated=LATER),
                                      message(7,23,ballot_body(REPO,new_sha,value),user=2,updated=LATER)])
            new_issue["updated_at"]="2026-12-04T00:01:09Z"
            self.scan(now+9)
            peer_reader.scan(REPO,now=now+9)
            for store,g in ((restart,standing),(peer_store,peer_grant)):
                revised,initial=store.collective_candidates(g,now=now+9,revisions=True)
                record=store.collective_record(g,revised)
                outcome=store.observe_collective_decision(g,revised,record,new_identity,ci(new_sha),now=now+9)
                self.assertEqual(outcome["status"],"accepted_observed")
                self.assertFalse(outcome["merge_allowed"])
                self.assertEqual(store.collective_record(g,initial)["last_observation"]["status"],
                                 "changes_requested")
            self.git.comments[3].update(body="Edited earlier vote",updated_at="2026-12-04T00:01:10Z")
            self.scan(now+10)
            self.assertFalse(any("predecessor" in c for c in
                restart.collective_candidates(standing,now=now+10,revisions=True)))
            return
        self.assertEqual(again.revision_candidates(standing,now=now+7),[])
        # Editing a ballot invalidates consensus even at a later timestamp.
        self.git.comments[-1].update(body=ballot_body(REPO,sha,
            dict(verdict="revise",reason="Changed my assessment.")),updated_at="2026-12-04T00:01:08Z")
        self.scan(now+8)
        local_context,=again.collective_candidates(standing,now=now+8)
        own=again.collective_record(standing,local_context)
        self.assertTrue(local_context["discussion_blocked"])
        self.assertEqual(again.observe_collective_decision(standing,local_context,own,merged,ci(sha),
            now=now+8)["status"],"discussion_unresolved")
        announcement["body"]=body+" Changed"
        self.scan(now+9)
        self.assertFalse(restored.result_review_current(evidence,now=now+9))
        self.assertFalse(again.integration_current(notice,now=now+9))
        self.assertEqual(again.collective_candidates(standing,now=now+9),[])
