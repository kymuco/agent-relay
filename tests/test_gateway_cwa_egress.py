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
