"""AR1: test CWA's real pre-generation boundary, never contact a provider.

Adapted from CWA v0.4.2 tests/test_browserless_dispatch_identity.py (MIT).
Unlike the existing Gateway fake-send tests, these execute BrowserlessHTTPClient.send
and its legacy generation path, intercepting the actual process launch.
"""
from contextlib import ExitStack, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from unittest import TestCase
from unittest.mock import patch
import json
import shutil

import chatgpt_web_adapter as cwa
import chatgpt_web_adapter.browserless_http as http
import chatgpt_web_adapter.conversation_prepare as prepare
import chatgpt_web_adapter.sentinel_bundle as sentinel
from chatgpt_web_adapter import legacy_client_core as core

from agent_control import ControlState
from agent_events import EventJournal
from gateway_cwa import GatewayCwaTransport
from project_planning_recovery import Failure


class ActualEgressTests(TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root=Path(folder.name)
        self.journal=EventJournal(root/"events.sqlite3","bot-5")
        self.control=ControlState(str(root/"control.json"))
        client=object.__new__(cwa.BrowserlessHTTPClient)
        client.auth=cwa.AuthData(cookies={})
        client.timeout=10
        client.base_headers={"user-agent":"offline-test"}
        client.curl_bin=shutil.which("curl.exe") or shutil.which("curl")
        self.assertTrue(client.curl_bin)
        client.prefetched_requirements=None
        client.prefetched_proof_header=None
        client.prefetched_ts=0.0
        client._file_cache={}
        client.debug_trace_dir=None
        client.debug_trace_sanitize=True
        client._debug_trace_counter=0
        client._browserless_lock=RLock()
        client._browserless_sending=False
        client.last_timing={}
        client.set_sentinel_bundle_provider=lambda _:None
        self.client=client
        self.transport=GatewayCwaTransport(client,self.journal,self.control)

    def hooks(self, *, prepared, before_ack, on_post):
        stack=ExitStack()
        self.addCleanup(stack.close)
        def fake_prepare(_client,payload,_headers):
            # Fresh temporary turns must not expose the prompt in prepare.
            self.assertNotIn("partial_query",payload)
            self.assertNotIn("synthetic private context",json.dumps(payload))
            return 200,{"status":"ok","conduit_token":"synthetic"}
        original=self.client._create_messages
        def create_messages(*a,**kw):
            result=original(*a,**kw)
            if before_ack:
                before_ack()
            return result
        for obj,name,value in (
            (http,"bootstrap_web_session",lambda _:True),
            (http,"suppress_web_session_debug_trace",nullcontext),
            (sentinel,"prepared_send_active",lambda:prepared),
            (self.client,"_get_ready_requirements",lambda:({"token":"synthetic"},None)),
            (self.client,"start_sentinel_bundle_refill",lambda **kw:None),
            (self.client,"_create_messages",create_messages),
            (prepare,"_prepare_json_request",fake_prepare),
            (core.subprocess,"Popen",on_post),
        ):
            stack.enter_context(patch.object(obj,name,value))
        return stack

    def test_fresh_temporary_ack_committed_before_actual_generation_process(self):
        from contextlib import closing
        for prepared in (False,True):
            with self.subTest(prepared=prepared):
                posts=[]
                def intercept(command,**kw):
                    posts.append(1)
                    arg=command[command.index("--data-binary")+1]
                    payload=json.loads(Path(arg[1:]).read_text(encoding="utf-8"))
                    uid=[m["id"] for m in payload["messages"] if m["author"]["role"]=="user"][0]
                    with closing(self.journal._connect()) as db:
                        row=db.execute("SELECT ack,receipt FROM gateway_cwa_turns ORDER BY rowid DESC LIMIT 1").fetchone()
                    self.assertEqual(json.loads(row[0])["user_message_id"],uid)
                    self.assertIsNone(row[1])
                    raise OSError("synthetic stop at generation boundary")
                with self.hooks(prepared=prepared,before_ack=None,on_post=intercept):
                    with self.assertRaises(Failure) as e:
                        self.transport.turn("synthetic private context",purpose="gateway.project_planning")
                self.assertEqual(e.exception.code,"gateway_transport_io")
                self.assertEqual(posts,[1])

    def test_global_stop_before_ack_prevents_actual_generation_process(self):
        for prepared in (False,True):
            with self.subTest(prepared=prepared):
                posts=[]
                def intercept(*a,**kw):
                    posts.append(1)
                    raise OSError("unexpected generation")
                with self.hooks(prepared=prepared,before_ack=self.control.stop,on_post=intercept):
                    with self.assertRaises(Failure) as e:
                        self.transport.turn("synthetic private context",purpose="gateway.project_planning")
                self.assertEqual(e.exception.code,"gateway_response_stopped")
                self.assertEqual(posts,[])
                self.control.resume()

    def test_owner_revoked_plan_before_ack_cannot_reach_generation(self):
        """Actual production planning path and real journal, not just global stop."""
        from agent_relay import AgentRelay
        from gateway_runtime import GatewayRuntime
        from gateway_cognition import GatewayCognition
        from github_gateway_mutation import GitHubMutationAdapter
        from threading import Event
        from types import SimpleNamespace
        import test_project_gateway_planning as fixture
        s=fixture.ScopedPlanningTests()
        s.scoped_exchange=True
        self.addCleanup(s.doCleanups)
        s.setUp()
        self.journal=s.f.j
        self.transport=GatewayCwaTransport(self.client,self.journal,self.control)
        route=object.__new__(GatewayRuntime)
        route.adapter=object.__new__(GitHubMutationAdapter)
        route.bridge=SimpleNamespace(agency_enabled=True)
        route.propose=self.transport
        cognition=GatewayCognition(self.transport)
        host=SimpleNamespace(project_planning=s.f.l,_gateway_runtime=route,
            _gateway_cognition=cognition,_gateway_cwa_blocked=True,
            config=SimpleNamespace(cwa_project_cognition_mode="legacy"),
            control=self.control,_shutdown=Event(),
            _run_permitted=lambda gen:self.control.permits(gen),
            _mission_policy=lambda gen=None:s.f.p)
        s.f.l.send=lambda prompt,*,purpose,client,**kw:cognition.collaboration(
            prompt,purpose=purpose,**kw)
        def revoke():
            s.f.a.revoke(s.gid,owner=10,policy=s.f.p,message_id=80)
        posts=[]
        def intercept(*a,**kw):
            posts.append(1)
            raise OSError("unexpected generation")
        with patch("project_gateway_planning.observe",return_value=s.source):
            with self.hooks(prepared=True,before_ack=revoke,on_post=intercept):
                AgentRelay._run_project_planning(host,s.c,s.f.p.generation)
        self.assertEqual(s.view()["revision"],0)
        self.assertIsNone(s.a.tick())
        self.assertEqual(posts,[],"revocation before ACK must prevent main generation")


class ScopedExchangeTests(TestCase):
    def setUp(self):
        from test_gateway_cwa import ProtectedCwaTests
        self.p=ProtectedCwaTests()
        self.addCleanup(self.p.doCleanups)
        self.p.setUp()
        self.transport=self.p.transport
        with self.transport._transaction() as db:
            db.execute("CREATE TABLE fixture_authority(live INTEGER NOT NULL)")
            db.execute("INSERT INTO fixture_authority VALUES (1)")

    def live(self,db):
        self.assertTrue(db.in_transaction)
        return db.execute("SELECT live FROM fixture_authority").fetchone()==(1,)

    def revoke(self):
        with self.transport._transaction() as db:
            db.execute("UPDATE fixture_authority SET live=0")

    def turn(self,transport=None,**changes):
        args=dict(purpose="gateway.project_planning",attempt_id="planning-claim-one",
                  snapshot=b"exact claim",generation=0,live=self.live)
        args.update(changes)
        return (transport or self.transport).scoped_turn("synthetic prompt",**args)

    def test_revoked_before_reserve_does_not_call_provider(self):
        self.revoke()
        with patch.object(cwa.BrowserlessHTTPClient,"send") as send:
            with self.assertRaises(Failure):
                self.turn()
            send.assert_not_called()
        self.assertEqual(self.p.rows(),[])

    def test_revoked_after_ack_retains_receipt_but_withholds_result(self):
        with self.p.send('{"ops":[]}',after_ack=self.revoke):
            with self.assertRaises(Failure) as e:
                self.turn()
        self.assertEqual(e.exception.code,"gateway_response_stopped")
        self.assertEqual(len(self.p.rows()),1)
        self.assertIsNotNone(self.p.rows()[0][1])
        self.assertIsNotNone(self.p.rows()[0][2])
        self.assertEqual(len(self.p.calls),1)

    def test_same_claim_concurrent_transports_dispatch_once(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        other=GatewayCwaTransport(self.p.client,self.p.journal,self.p.control)
        barrier=Barrier(2,timeout=10)
        def attempt(t):
            barrier.wait()
            try:
                return self.turn(t)
            except Failure:
                return None
        with self.p.send('{"ops":[]}'), ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(attempt,t) for t in (self.transport,other)]
            result=[f.result(timeout=15) for f in futures]
        self.assertEqual(sum(r is not None for r in result),1)
        self.assertEqual(len(self.p.calls),1)
        self.assertEqual(len(self.p.rows()),1)
        with patch.object(cwa.BrowserlessHTTPClient,"send") as send:
            with self.assertRaises(Failure):
                self.turn(other,snapshot=b"changed snapshot")
            send.assert_not_called()

    def test_unsupported_purpose_or_wrong_generation_never_reserves(self):
        with patch.object(cwa.BrowserlessHTTPClient,"send") as send:
            for change in (dict(purpose="gateway.main"),dict(generation=1),
                           dict(attempt_id=""),dict(snapshot=b""),dict(live=None)):
                with self.subTest(change=change),self.assertRaises(Failure):
                    self.turn(**change)
            send.assert_not_called()
        self.assertEqual(self.p.rows(),[])


class HostScopedExchangeTests(TestCase):
    def setUp(self):
        from gateway_runtime import GatewayRuntime
        from gateway_cognition import GatewayCognition
        from github_gateway_mutation import GitHubMutationAdapter
        from threading import Event
        from types import SimpleNamespace
        from test_gateway_cwa import ProtectedCwaTests
        import test_project_gateway_planning as fixture
        self.s=fixture.ScopedPlanningTests()
        self.s.scoped_exchange=True
        self.addCleanup(self.s.doCleanups)
        self.s.setUp()
        self.p=ProtectedCwaTests()
        self.addCleanup(self.p.doCleanups)
        self.p.setUp()
        self.p.journal=self.s.f.j
        self.p.transport=GatewayCwaTransport(self.p.client,self.p.journal,self.p.control)
        route=object.__new__(GatewayRuntime)
        route.adapter=object.__new__(GitHubMutationAdapter)
        route.bridge=SimpleNamespace(agency_enabled=True)
        route.propose=self.p.transport
        self.host=SimpleNamespace(project_planning=self.s.f.l,_gateway_runtime=route,
            _gateway_cognition=GatewayCognition(route.propose),_gateway_cwa_blocked=True,
            config=SimpleNamespace(cwa_project_cognition_mode="legacy"),
            control=self.p.control,_shutdown=Event(),
            _run_permitted=lambda gen:self.p.control.permits(gen),
            _mission_policy=lambda gen=None:self.s.f.p)
        self.s.f.l.send=lambda *a,**kw:self.fail("legacy sender must not execute")

    def run_host(self,after_ack=None,ops=None):
        from agent_relay import AgentRelay
        from test_project_bound_planning import semantic
        response=json.dumps(dict(schema="project.planning.semantic.v2",reason="Correct defect",
                                  ops=[semantic("a.py")] if ops is None else ops))
        with patch("project_gateway_planning.observe",return_value=self.s.source):
            with self.p.send(response,after_ack=after_ack):
                AgentRelay._run_project_planning(self.host,self.s.c,self.s.f.p.generation)

    def test_host_accepts_valid_bound_response_through_scoped_transport(self):
        self.run_host()
        self.assertEqual(len(self.p.calls),1)
        self.assertEqual(len(self.p.rows()),1)
        intent,ack,receipt=self.p.rows()[0]
        self.assertEqual(json.loads(intent)["attempt_id"],"project-planning-"+self.s.c["id"])
        self.assertIsNotNone(ack)
        self.assertIsNotNone(receipt)
        self.assertEqual(self.s.view()["revision"],1)
        self.assertEqual(self.s.a.tick()["kind"],"mission")

    def test_host_retains_late_revoked_receipt_without_applying_plan(self):
        def revoke():
            self.s.f.a.revoke(self.s.gid,owner=10,policy=self.s.f.p,message_id=80)
        self.run_host(after_ack=revoke)
        self.assertEqual(len(self.p.calls),1)
        self.assertIsNotNone(self.p.rows()[0][2])
        self.assertEqual(self.s.view()["revision"],0)
        self.assertIsNone(self.s.a.tick())

    def test_claim_chooses_protocol_not_model_or_finish_caller(self):
        self.assertEqual(self.s.c.get("cognition_protocol"),"gateway.scoped.v1")
        self.s.save()
        self.assertTrue(self.s.f.l.finish(self.s.c,self.s.f.p,
            decision=self.s.decision([__import__("test_project_gateway_planning").op("first","a.py")]),
            cid="fabricated",bound=False))
        self.assertEqual(self.s.view()["revision"],0)
        self.assertIsNone(self.s.a.tick())

    def test_unverified_format_failure_cannot_buy_new_attempt(self):
        self.s.save()
        failure=Failure("response","task_priority",cid="fabricated")
        self.assertTrue(self.s.f.l.finish(self.s.c,self.s.f.p,failure=failure))
        v=self.s.f.l.status(self.s.c["id"],owner=10,policy=self.s.f.p)
        self.assertFalse(v["failure"]["recovery_eligible"])
        self.assertIsNone(self.s.a.tick())

    def test_valid_receipt_for_wrong_attempt_cannot_apply(self):
        from project_bound_planning import prompt,decision
        from test_project_bound_planning import semantic
        self.s.save()
        with self.s.f.k.transaction() as db:
            original=prompt(db,self.s.c,self.s.source)
        response=json.dumps(dict(schema="project.planning.semantic.v2",reason="Correct defect",
                                  ops=[semantic("a.py")]))
        with self.p.send(response):
            # Same bytes and generation, different durable attempt.
            reply=self.p.transport.scoped_turn(original,purpose="gateway.project_planning",
                attempt_id="foreign-attempt",snapshot=original.encode("utf-8"),
                generation=self.s.c["generation"],live=lambda db:True)
        d=decision(response,self.s.c,self.s.sha)
        self.assertTrue(self.s.f.l.finish(self.s.c,self.s.f.p,decision=d,
                                         cid=reply.conversation_id,bound=True))
        self.assertEqual(self.s.view()["revision"],0)
        self.assertIsNone(self.s.a.tick())

    def test_scoped_claim_cannot_use_legacy_senders(self):
        self.s.save()
        with self.assertRaises(Failure) as e:
            self.s.f.l.turn(self.s.c,source=self.s.source)
        self.assertEqual(e.exception.code,"planning_source_route_denied")
        with self.assertRaises(Failure) as e:
            self.s.f.l.turn_bound(self.s.c,source=self.s.source)
        self.assertEqual(e.exception.code,"planning_source_route_denied")
        self.assertEqual(self.p.rows(),[])
        self.assertEqual(self.s.view()["revision"],0)

    def test_actual_host_format_recovery_uses_new_claim_and_attempt(self):
        from test_project_bound_planning import semantic
        self.run_host(ops=[dict(semantic("a.py"),priority="high")])
        first=self.s.c["id"]
        status=self.s.f.l.status(first,owner=10,policy=self.s.f.p)
        self.assertEqual(status["failure"]["code"],"task_priority")
        self.assertTrue(status["failure"]["recovery_eligible"])
        self.assertEqual(self.s.a.tick()["kind"],"plan")
        self.s.c=self.s.f.l.claim(self.s.f.p)
        self.assertNotEqual(first,self.s.c["id"])
        self.assertEqual(self.s.c["cognition_protocol"],"gateway.scoped.v1")
        self.run_host(ops=[semantic("a.py"),semantic("src/b.py")])
        self.assertEqual(self.s.view()["revision"],1)
        self.assertEqual(len(self.s.view()["tasks"]),2)
        self.assertEqual(len(self.p.calls),2)
        self.assertEqual([json.loads(row[0])["attempt_id"] for row in self.p.rows()],
                         ["project-planning-"+first,"project-planning-"+self.s.c["id"]])
        self.assertEqual(self.s.f.a.show(self.s.gid,owner=10,policy=self.s.f.p)["used"],
                         dict(plan=2,mission=0))
        self.assertEqual(self.s.a.tick()["kind"],"mission")

    def test_restart_invalidates_claim_without_replaying_attempt(self):
        self.s.save()
        self.s.f.l.recover()
        self.assertFalse(self.s.f.l.finish(self.s.c,self.s.f.p,
            decision=self.s.decision([]),cid="fabricated",bound=False))
        self.assertFalse(self.s.f.l.live(self.s.c,self.s.f.p))
        self.assertEqual(self.s.view()["revision"],0)
        self.assertIsNone(self.s.a.tick())
        self.assertEqual(self.p.calls,[])
