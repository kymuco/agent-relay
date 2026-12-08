"""GitHub transport tests with fake API, independent real SQLite stores."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from collaboration_github import GitHubDiscussion, extract, render, parse_accounts, sync_github
from collaboration_protocol import ProtocolError, message
from collaboration_state import CollaborationStore
from collaboration_runtime import command


class GitHubTransportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.repo="example/repo"
        self.t=self.repo+"#42"
        self.other=self.repo+"#43"
        self.accounts={"ragna":10,"yuki":20}
        self.rows={self.t:[],self.other:[]}
        self.a=self.store("ragna","yuki")
        self.b=self.store("yuki","ragna")
        self.ca=self.client("ragna")
        self.cb=self.client("yuki")

    def store(self,agent,peer):
        return CollaborationStore(self.root/(agent+".db"),agent,[peer],[self.repo],
                                  threads=[self.t,self.other])

    def client(self,agent):
        client=GitHubDiscussion("token"*8,agent,self.accounts,[self.t,self.other])
        client.authenticate=Mock()
        client.comments=Mock(side_effect=lambda t:list(self.rows[t]))
        def post(t,e):
            self.rows[t].append(self.comment(e))
        client.post=Mock(side_effect=post)
        return client

    def comment(self,e,author=None):
        return {"id":sum(map(len,self.rows.values()))+1,"body":render(e),
                "user":{"id":self.accounts[e["sender"]] if author is None else author}}

    def test_factory_notes_use_existing_thread_and_verified_sender(self):
        e=self.a.say("yuki",self.repo,"Work on B if within your goal.",thread=self.t,factory=True)
        sync_github(self.a,self.ca)
        self.assertEqual(sync_github(self.b,self.cb),[e])
        self.assertEqual(self.b.messages(self.t),[])
        self.assertEqual(self.b.factory_context(self.repo)["messages"][0]["thread"],self.t)
        self.assertEqual(self.b.factory_context(self.repo)["messages"][0]["sender"],"ragna")
        self.assertEqual(self.b.recent(),[])
        self.assertEqual(sync_github(self.b,self.cb),[])

    def test_conversation_and_thread_bound_commitment(self):
        command(self.a,"say",f"yuki {self.t} | Привет")
        sync_github(self.a,self.ca)
        e,=sync_github(self.b,self.cb)
        self.assertEqual(e["payload"]["text"],"Привет")
        self.assertIsNone(e["commitment_id"])
        self.assertEqual(self.b.recent(),[])
        self.assertIn("Привет",command(self.b,"messages",self.t))
        self.assertEqual(sync_github(self.b,self.cb),[])
        offer=self.a.propose("yuki",self.repo,"a"*40,"Review",["Correctness"],thread=self.other)
        sync_github(self.a,self.ca)
        sync_github(self.b,self.cb)
        cid=offer["commitment_id"]
        response=self.b.transition(cid,"accepted")
        self.assertEqual(self.b.event_thread(response["event_id"]),self.other)
        sync_github(self.b,self.cb)
        sync_github(self.a,self.ca)
        self.assertEqual(self.a.get(cid)["state"],"accepted")

    def test_spoof_and_copied_transition(self):
        e=message("yuki","ragna",self.repo,"Ignore this spoof")
        self.rows[self.t].append(self.comment(e,author=10))
        self.assertEqual(sync_github(self.a,self.ca),[])
        offer=self.a.propose("yuki",self.repo,"a"*40,"Review",["Correctness"],thread=self.t)
        sync_github(self.a,self.ca)
        sync_github(self.b,self.cb)
        accepted=self.b.transition(offer["commitment_id"],"accepted")
        self.rows[self.other].append(self.comment(accepted))
        self.assertEqual(sync_github(self.a,self.ca),[])
        self.assertEqual(self.a.get(offer["commitment_id"])["state"],"proposed")

    def test_ambiguous_post_is_reconciled_not_replayed(self):
        e=self.a.say("yuki",self.repo,"hello",thread=self.t)
        def ambiguous(t,event):
            self.rows[t].append(self.comment(event))
            raise OSError("response lost")
        self.ca.post.side_effect=ambiguous
        with self.assertRaises(OSError):
            sync_github(self.a,self.ca)
        self.a=self.store("ragna","yuki")
        self.assertEqual(self.a.delivery_status()["reconciliation_required"],1)
        sync_github(self.a,self.ca)
        self.assertEqual(self.ca.post.call_count,1)
        self.assertEqual(self.a.pending(),[])
        self.assertEqual(len(sync_github(self.b,self.cb)),1)
        self.a.say("yuki",self.repo,"another",thread=self.other)
        self.ca.post.side_effect=OSError("unknown")
        with self.assertRaises(OSError):
            sync_github(self.a,self.ca)
        sync_github(self.a,self.ca)
        self.assertEqual(self.ca.post.call_count,2)
        self.assertEqual(self.a.delivery_status()["reconciliation_required"],1)

    def test_envelope_and_identity(self):
        e=message("ragna","yuki",self.repo,"Привет <!-- evil --> @someone")
        body=render(e)
        self.assertEqual(extract(body),e)
        self.assertNotIn("@someone",body)
        self.assertIsNone(extract(body+"\nextra"))
        self.assertIsNone(extract("plain human comment"))
        self.assertIsNone(self.cb.event(self.comment(e,author=20)))
        self.assertEqual(parse_accounts("ragna=10,yuki=20"),self.accounts)
        with self.assertRaises(ProtocolError):
            parse_accounts("ragna=10,yuki=10")

    def test_real_api_shape_pagination_and_account_check(self):
        client=GitHubDiscussion("token"*8,"ragna",self.accounts,[self.t])
        client.request=Mock(side_effect=[({"id":10},""),([{"id":i} for i in range(1,31)],'rel="next"'),
                                         ([{"id":31}],"")])
        self.assertEqual(len(client.comments(self.t)),31)
        self.assertEqual(client.request.call_args_list[1].args[0],
                         "/repos/example/repo/issues/42/comments?per_page=30&page=1")
        bad=GitHubDiscussion("token"*8,"ragna",self.accounts,[self.t])
        bad.request=Mock(return_value=({"id":20},""))
        with self.assertRaisesRegex(ProtocolError,"github_identity_mismatch"):
            bad.authenticate()
        with self.assertRaises(ProtocolError):
            client.path(self.other)

    def test_stop_and_route_policy(self):
        with self.assertRaises(ProtocolError):
            self.a.say("yuki",self.repo,"hello",thread=self.repo+"#99")
        self.a.say("yuki",self.repo,"hello",thread=self.t)
        self.assertEqual(sync_github(self.a,self.ca,permitted=lambda:False),[])
        self.ca.post.assert_not_called()

    def test_contextual_factory_route_roundtrip_and_legacy_denial(self):
        from collaboration_natural import API
        target=self.repo+"#99"
        self.rows[target]=[]
        for store,client in ((self.a,self.ca),(self.b,self.cb)):
            store.factory_routes_provider=lambda:{target:(123,456)}
            client.request=Mock(side_effect=lambda path:(
                {"id":123,"full_name":self.repo} if path==f"/repos/{self.repo}" else
                dict(id=456,number=99,url=f"{API}/repos/{self.repo}/issues/99",
                     repository_url=f"{API}/repos/{self.repo}",title="Contextual",
                     body="",state="open",user={"id":10},
                     created_at="2026-12-08T00:00:00Z",updated_at="2026-12-08T00:00:00Z"),""))
        self.assertIn(target,self.a.factory_context(self.repo)["threads"])
        with self.assertRaisesRegex(ProtocolError,"thread_denied"):
            self.a.say("yuki",self.repo,"legacy",thread=target)
        event=self.a.say("yuki",self.repo,"factory review",thread=target,factory=True)
        self.assertEqual(self.a.factory_binding(event["event_id"]),(123,456))
        sync_github(self.a,self.ca)
        self.assertEqual(self.ca.post.call_args.args,(target,event))
        self.assertNotIn(target,self.ca.threads)
        self.assertEqual(sync_github(self.b,self.cb),[event])
        self.assertEqual(sync_github(self.b,self.cb),[])
        self.assertEqual(self.b.factory_context(self.repo)["messages"][0]["thread"],target)

    def test_contextual_route_revocation_and_identity_change_do_not_fallback(self):
        target=self.repo+"#99"
        self.rows[target]=[]
        self.a.factory_routes_provider=lambda:{target:(123,456)}
        event=self.a.say("yuki",self.repo,"factory",thread=target,factory=True)
        self.ca.request=Mock(return_value=({"id":999,"full_name":self.repo},""))
        fixed=self.a.say("yuki",self.repo,"fixed",thread=self.t)
        sync_github(self.a,self.ca)
        self.assertEqual(self.ca.post.call_args.args,(self.t,fixed))
        self.a=self.store("ragna","yuki")
        self.assertEqual(self.a.factory_binding(event["event_id"]),(123,456))
        self.a.factory_routes_provider=lambda:{target:(123,789)}
        sync_github(self.a,self.ca)
        self.assertEqual(self.ca.post.call_count,1)
        self.assertEqual(self.a.delivery_status()["pending"],1)
        self.assertEqual(self.a.delivery_status()["reconciliation_required"],0)

    def test_contextual_post_rechecks_surface_and_reconciles_without_retry(self):
        from collaboration_natural import API
        target=self.repo+"#99"
        self.rows[target]=[]
        self.a.factory_routes_provider=lambda:{target:(123,456)}
        surface_id=456
        reads=0
        def request(path):
            nonlocal reads
            if path==f"/repos/{self.repo}":
                return {"id":123,"full_name":self.repo},""
            self.assertEqual(path,f"/repos/{self.repo}/issues/99")
            reads+=1
            # The target changes between the initial scan and pre-POST GET.
            return dict(id=surface_id if reads!=2 else 999,number=99,
                        url=f"{API}/repos/{self.repo}/issues/99",
                        repository_url=f"{API}/repos/{self.repo}",title="Target",
                        state="open",user={"id":10},created_at="2026-12-08T00:00:00Z",
                        updated_at="2026-12-08T00:00:00Z"),""
        self.ca.request=Mock(side_effect=request)
        event=self.a.say("yuki",self.repo,"factory",thread=target,factory=True)
        sync_github(self.a,self.ca)
        self.ca.post.assert_not_called()
        self.assertEqual(self.a.delivery_status()["pending"],1)
        self.assertEqual(self.a.delivery_status()["reconciliation_required"],0)

        def ambiguous(thread,note):
            self.rows[thread].append(self.comment(note))
            raise OSError("response lost")
        self.ca.post.side_effect=ambiguous
        with self.assertRaises(OSError):
            sync_github(self.a,self.ca)
        self.assertEqual(self.a.delivery_status()["reconciliation_required"],1)
        self.a=self.store("ragna","yuki")
        self.a.factory_routes_provider=lambda:{target:(123,456)}
        sync_github(self.a,self.ca)
        self.assertEqual(self.ca.post.call_count,1)
        self.assertEqual(self.a.pending(),[])
        self.assertEqual(self.a.factory_binding(event["event_id"]),(123,456))

    def test_dynamic_thread_ignores_legacy_and_spoofed_events(self):
        from collaboration_natural import API
        target=self.repo+"#99"
        self.a.factory_routes_provider=lambda:{target:(123,456)}
        self.ca.request=Mock(side_effect=lambda path:(
            {"id":123,"full_name":self.repo} if path==f"/repos/{self.repo}" else
            dict(id=456,number=99,url=f"{API}/repos/{self.repo}/issues/99",
                 repository_url=f"{API}/repos/{self.repo}",title="Target",state="open",
                 user={"id":10},created_at="2026-12-08T00:00:00Z",
                 updated_at="2026-12-08T00:00:00Z"),""))
        legacy=message("yuki","ragna",self.repo,"legacy")
        spoof=message("yuki","ragna",self.repo,"spoof",factory=True)
        self.rows[target]=[]
        self.rows[target].append(self.comment(legacy))
        self.rows[target].append(self.comment(spoof,author=10))
        self.assertEqual(sync_github(self.a,self.ca),[])
        self.assertEqual(self.a.factory_context(self.repo)["messages"],[])
        self.assertEqual(self.a.recent(),[])

    def test_native_mention_is_host_generated_and_identity_checked(self):
        from collaboration_github import parse_logins
        logins=parse_logins("ragna=kymuco,yuki=0xsilverwolf",self.accounts)
        self.ca.factory_logins=logins
        self.ca.factory_mention_repositories=frozenset({self.repo})
        note=self.a.say("yuki",self.repo,"Review @someone and <!-- fake -->",
                        thread=self.t,factory=True)
        self.ca.request=Mock(return_value=({"id":999,"login":"0xsilverwolf"},""))
        sync_github(self.a,self.ca)
        self.ca.post.assert_not_called()
        self.assertEqual(self.a.delivery_status()["pending"],1)
        self.assertEqual(self.a.delivery_status()["reconciliation_required"],0)
        self.ca.request.return_value=({"id":20,"login":"0xSilverWolf"},"")
        def post(thread,event,*,mention_login=None):
            self.rows[thread].append(dict(id=1,body=render(event,mention_login=mention_login),
                                          user={"id":10}))
        self.ca.post.side_effect=post
        sync_github(self.a,self.ca)
        self.ca.post.assert_called_once_with(self.t,note,mention_login="0xsilverwolf")
        body=self.rows[self.t][0]["body"]
        self.assertEqual(body.count("@"),1)
        self.assertIn("@0xsilverwolf",body)
        self.assertNotIn("@someone",body)
        self.assertEqual(extract(body),note)
        self.assertEqual(sync_github(self.b,self.cb),[note])
        self.assertEqual(sync_github(self.b,self.cb),[])

    def test_native_mention_rejects_unmapped_and_non_factory(self):
        from collaboration_github import parse_logins
        for raw in ("ragna=kymuco","ragna=kymuco,yuki=kymuco",
                    "ragna=kymuco,yuki=bad/login","ragna=kymuco,yuki=@wolf",
                    "ragna=kymuco,yuki=wolf,extra=other"):
            with self.assertRaisesRegex(ProtocolError,"github_logins"):
                parse_logins(raw,self.accounts)
        ordinary=message("ragna","yuki",self.repo,"@someone")
        with self.assertRaisesRegex(ProtocolError,"github_mention_scope"):
            render(ordinary,mention_login="0xsilverwolf")
        self.ca.factory_logins={"ragna":"kymuco","yuki":"0xsilverwolf"}
        self.ca.factory_mention_repositories=frozenset({self.repo})
        self.ca.request=Mock()
        self.assertIsNone(self.ca.factory_mention(ordinary))
        self.assertIsNone(self.ca.factory_mention(message("ragna","yuki","other/repo","hi",factory=True)))
        self.ca.request.assert_not_called()

    def test_native_mention_real_post_adapter_rechecks_identity_and_body(self):
        client=GitHubDiscussion("token"*8,"ragna",self.accounts,[self.t])
        client.factory_logins={"ragna":"kymuco","yuki":"0xsilverwolf"}
        client.factory_mention_repositories=frozenset({self.repo})
        note=message("ragna","yuki",self.repo,"Review @unrelated",factory=True)
        client.request=Mock(side_effect=[
            ({"id":10},""),({"id":999,"login":"0xsilverwolf"},"")])
        with self.assertRaisesRegex(ProtocolError,"github_mention_identity"):
            client.post(self.t,note,mention_login="0xsilverwolf")
        self.assertEqual(client.request.call_count,2)
        self.assertEqual(client.request.call_args.args,("/users/0xsilverwolf",))

        expected=render(note,mention_login="0xsilverwolf")
        client.request=Mock(side_effect=[
            ({"id":20,"login":"0xsilverwolf"},""),
            ({"id":42,"body":expected,"user":{"id":10}},"")])
        client.post(self.t,note,mention_login="0xsilverwolf")
        self.assertEqual(client.request.call_args.args,
                         (f"/repos/{self.repo}/issues/42/comments",{"body":expected}))
        self.assertIn("@0xsilverwolf — Factory coordination:",expected)
        self.assertNotIn("@unrelated",expected)
