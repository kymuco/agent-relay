"""Mixed Native/Gateway route regressions using real local work/claim state."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from action_dispatch import DispatchClaims
from action_policy import Source, explicit_write, evaluate, request_digest
from agent_control import ControlState
from agent_relay import AgentRelay
from gateway_bootstrap import factory_from_env
from gateway_cwa import GatewayCwaTransport, BrowserlessHTTPClient
from gateway_runtime import GatewayRuntime
from gateway_trusted_workers import TrustedNativeWorkers
from github_work import ChatRegistry
from local_codex import WorkState


class MixedWorkersTests(TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root=Path(folder.name)
        self.root=root
        self.control=ControlState(str(root/"control.json"))
        self.registry=ChatRegistry(str(root/"chats.json"),main_id="main")
        self.registry.remember("coordinator","old-controller")
        self.registry.remember("developer","old-developer")
        self.coordinator=object.__new__(BrowserlessHTTPClient)
        self.developer=object.__new__(BrowserlessHTTPClient)
        self.workers=TrustedNativeWorkers(self.coordinator,self.developer,self.registry,
            {"native":"owner/native"},frozenset({10}))
        self.work=WorkState(str(root/"work.json"))
        self.claims=DispatchClaims(str(root/"claims.sqlite3"))
        self.config=SimpleNamespace(chat_id=-123,allowed_user_ids=frozenset({10,11}),
            mission_allowed_user_ids=frozenset({10}),work_allowed_user_ids=frozenset({10,11}),
            action_auto_projects=frozenset({"native","protected"}),work_executor="github",
            work_github_login="",peers=frozenset(),peer_bot_ids=frozenset(),bot_aliases=())
        runtime=object.__new__(GatewayRuntime)
        runtime.native_workers=self.workers
        self.host=SimpleNamespace(config=self.config,bot_id=5,bot_username="ragna",
            agent_name="Ragna",work=self.work,work_repos={"native":"owner/native","protected":"owner/protected"},
            work_projects={"native":root,"protected":root},action_claims=self.claims,
            _gateway_runtime=runtime,_gateway_cwa_blocked=True,
            _gateway_required_projects={"protected":("owner/protected",55)},
            _run_permitted=self.control.permits)
        self.request="/execute@ragna start native coordinated implement feature"
        self.message={"text":self.request,"from":{"id":10,"is_bot":False},
                      "chat":{"id":-123,"type":"supergroup"},"message_id":6}
        self.source=Source(5,-123,1,6,10,self.control.generation(),request_digest(self.request))
        self.observation=explicit_write(self.request,"ragna")
        self.decision=evaluate(self.observation,source=self.source,authorized=True,
            generation_current=True,projects=self.host.work_repos,
            auto_projects=self.config.action_auto_projects,executor="github",
            work=self.work.admission_snapshot(),bound_card=None)
        self.branch="agentrelay/bot-5/"+uuid4().hex
        self.calls=[]

    def admit(self):
        return self.workers.authorize(self.host,self.observation,self.decision,self.source,self.message)

    def reserve(self):
        self.assertTrue(self.claims.claim(self.source,self.decision.proposal_id))
        return self.work.start("native",branch=self.branch,proposal_id=self.decision.proposal_id,
            repository="owner/native",task="implement feature",delegation="coordinated")

    def background(self, admission, wid, **changes):
        args=dict(work_id=wid,project="native",repo="owner/native",task="implement feature",
                  generation=self.source.generation,branch=self.branch,delegation="coordinated",
                  human_request=self.request,permitted=lambda:True)
        args.update(changes)
        return self.workers.background(self.host,admission,**args)

    def fake_send(self, *, wrong=False, no_ack=False, stop_before_ack=False):
        def fake(client,prompt,**kw):
            self.calls.append((client,prompt,kw))
            cid="old-controller" if client is self.coordinator else "old-developer"
            self.assertEqual((kw["conversation"],kw["model"],kw["reasoning_effort"],
                              kw["temporary"],kw["verify_final_text"]),
                             (cid,"gpt-6-2-thinking","high",False,True))
            if stop_before_ack:
                self.control.stop()
                self.control.resume()
            if not no_ack:
                kw["on_dispatch_identity"](dict(conversation_id=cid,
                    parent_message_id="parent",user_message_id="user",temporary=False))
            result_cid="other" if wrong else cid
            return SimpleNamespace(text='{"action":"delegate","instruction":"implement feature"}',
                submitted_user_message_id="user",
                request=SimpleNamespace(conversation_id=result_cid,parent_message_id="parent",
                    requested_model="gpt-6-2-thinking",sent_model="gpt-6-2-thinking",
                    observed_model="gpt-6-2-thinking",requested_reasoning_effort="high",
                    sent_reasoning_effort="extended",observed_reasoning_effort="extended",
                    temporary=False,is_continuation=True,has_media=False,handoff_recovery_mode=None),
                conversation=SimpleNamespace(conversation_id=result_cid,
                    message_id="assistant",finish_reason="stop"))
        return patch.object(BrowserlessHTTPClient,"send",fake)

    def idle_fixture(self):
        self.workers.factory_enabled=True
        self.config.factory_idle_attention=True
        self.config.factory_native_chat_activity=True
        self.config.work_github_login="kymuco"
        self.host.control=self.control
        self.host.natural_collaboration=SimpleNamespace(
            repositories=("owner/native",),mention_login="kymuco",agent="ragna",
            accounts={"ragna":1,"silverwolf":2})
        event=dict(repository="owner/native",repository_id=99,kind="direct_text_mention",
            object_kind="comment",remote_id=10,number=3,recipient="ragna",sender="silverwolf",
            sender_account_id=2,authority="none",dispatch_allowed=False,text_excerpt="@kymuco review")
        return event

    def test_idle_attention_uses_coordinator_only_and_keeps_personality_free(self):
        event=self.idle_fixture()
        claim=Mock(return_value=True)
        personality=Mock()
        self.host._gateway_runtime.personality=personality
        with self.fake_send():
            result=self.workers.attend(self.host,event,0,project="native",repo="owner/native",
                claim=claim,idle=lambda:True)
        self.assertTrue(result)
        self.assertEqual(len(self.calls),1)
        self.assertIs(self.calls[0][0],self.coordinator)
        self.assertEqual(self.calls[0][2]["conversation"],"old-controller")
        self.assertIn("private reflection only",self.calls[0][1])
        self.assertNotIn("Owner message:",self.calls[0][1])
        claim.assert_called_once()
        personality.reply.assert_not_called()
        personality.attend.assert_not_called()
        self.assertEqual(self.workers.chat_states({"native":"owner/native"})[0]["state"],
                         "idle_attention_returned")
        self.assertIsNone(self.workers.chat_states({"native":"owner/native"})[0]["work_id"])

    def test_idle_native_response_opt_in_is_scoped_and_does_not_grant_work(self):
        event=self.idle_fixture()
        self.config.factory_idle_native_response=True
        with self.fake_send():
            self.workers.attend(self.host,event,0,project="native",repo="owner/native",
                claim=lambda:True,idle=lambda:True)
        prompt=self.calls[0][1]
        self.assertIn("authenticated login is kymuco",prompt)
        self.assertIn("leave one ordinary reply/comment",prompt)
        self.assertIn("exact observed issue or pull request",prompt)
        self.assertIn("Do not start work",prompt)
        self.assertIn("Do not publish on another thread",prompt)

    def test_project_awareness_is_read_only_even_with_native_response_enabled(self):
        event=self.idle_fixture()
        event["kind"]="project_discussion"
        claim=Mock(return_value=True)
        self.config.factory_idle_native_response=True
        with patch.object(BrowserlessHTTPClient,"send") as send:
            with self.assertRaises(ValueError):
                self.workers.attend(self.host,event,0,project="native",repo="owner/native",
                    claim=claim,idle=lambda:True)
            claim.assert_not_called()
            send.assert_not_called()
        self.config.factory_project_awareness=True
        with self.fake_send():
            self.workers.attend(self.host,event,0,project="native",repo="owner/native",
                claim=claim,idle=lambda:True)
        prompt=self.calls[0][1]
        self.assertIn("without a direct address",prompt)
        self.assertIn("read-only inspection",prompt)
        self.assertIn("Do not publish anything",prompt)
        self.assertNotIn("leave one ordinary reply/comment",prompt)
        claim.assert_called_once()

    def test_idle_coordinator_observes_peer_artifacts_without_runtime_claim(self):
        event=self.idle_fixture()
        self.config.factory_project_awareness=True
        self.host.natural_collaboration.factory_peer_activity=Mock(return_value=dict(
            repository="owner/native",peers=[dict(agent="silverwolf",runtime_status="unknown",
                open_surfaces=[dict(number=7,title_excerpt="Shared component")])],
            authority="none",dispatch_allowed=False))
        with self.fake_send():
            self.workers.attend(self.host,event,0,project="native",repo="owner/native",
                claim=lambda:True,idle=lambda:True)
        prompt=self.calls[0][1]
        self.assertIn("observed_peer_activity",prompt)
        self.assertIn("Shared component",prompt)
        self.assertIn("not live worker status",prompt)
        self.assertIn("Do not start work",prompt)
        self.host.natural_collaboration.factory_peer_activity.assert_called_once()

    def proactive_fixture(self):
        event=self.idle_fixture()
        event.update(kind="project_surface",object_kind="surface",surface_kind="pr",
                     state="open",title_excerpt="Shared component")
        self.config.factory_project_awareness=True
        self.config.factory_idle_native_response=True
        self.config.factory_proactive_assistance=True
        return event

    def test_proactive_opportunity_is_optional_native_comment_not_work(self):
        event=self.proactive_fixture()
        claim=Mock(return_value=True)
        personality=Mock()
        self.host._gateway_runtime.personality=personality
        with self.fake_send():
            self.workers.attend(self.host,event,0,project="native",repo="owner/native",
                claim=claim,idle=lambda:True,proactive_offer=True)
        prompt=self.calls[-1][1]
        self.assertIn("single proactive assistance opportunity",prompt)
        self.assertIn("at most one ordinary comment",prompt)
        self.assertIn("numeric surface ID",prompt)
        self.assertIn("not authorization to execute",prompt)
        self.assertIn("Do not start work",prompt)
        claim.assert_called_once()
        personality.reply.assert_not_called()
        self.assertEqual(self.workers.chat_states({"native":"owner/native"})[0]["activity"],
                         "proactive_assistance")

    def test_proactive_offer_rejects_wrong_kind_and_revoked_opt_in(self):
        event=self.proactive_fixture()
        claim=Mock(return_value=True)
        with patch.object(BrowserlessHTTPClient,"send") as send:
            with self.assertRaises(ValueError):
                self.workers.attend(self.host,{**event,"kind":"project_discussion","object_kind":"comment"},
                    0,project="native",repo="owner/native",claim=claim,idle=lambda:True,
                    proactive_offer=True)
            self.config.factory_proactive_assistance=False
            self.assertIsNone(self.workers.attend(self.host,event,0,project="native",repo="owner/native",
                claim=claim,idle=lambda:True,proactive_offer=True))
            claim.assert_not_called()
            send.assert_not_called()

    def test_host_proactive_offer_reserves_before_coordinator_without_work_dispatch(self):
        event=self.proactive_fixture()
        store=self.host.natural_collaboration
        store.pending_idle_attention=Mock(return_value=[event])
        store.claim_idle_attention=Mock(return_value=True)
        store.settle_idle_attention=Mock()
        self.host.api=Mock()
        self.host._dispatch_native_action=Mock()
        self.host._gateway_runtime.personality=Mock()
        with self.fake_send():
            AgentRelay._factory_idle_attention_once(self.host,0)
        self.assertEqual(len(self.calls),1)
        self.assertIs(self.calls[0][0],self.coordinator)
        self.assertIn("single proactive assistance opportunity",self.calls[0][1])
        self.assertTrue(store.claim_idle_attention.call_args.kwargs["proactive_offer"])
        store.settle_idle_attention.assert_called_once_with(event,returned=True)
        self.host._dispatch_native_action.assert_not_called()
        self.host.api.call.assert_not_called()
        self.host._gateway_runtime.personality.reply.assert_not_called()

    def test_idle_agreement_is_private_assessment_not_dispatch(self):
        event=self.idle_fixture()
        event["revision_sha256"]="a"*64
        self.config.factory_project_awareness=True
        self.config.factory_idle_native_response=True
        self.config.factory_proactive_assistance=True
        self.config.factory_shared_agreement=True
        store=self.host.natural_collaboration
        context=dict(repository="owner/native",number=3,agent="ragna",peer="silverwolf",
                     comments=[dict(remote_id=10,revision="a"*64,actor="silverwolf")])
        store.agreement_context=Mock(return_value=context)
        store.record_agreement_assessment=Mock(return_value=True)
        claim=Mock(return_value=True)
        proposal=dict(goal="Shared feature",responsibilities={"ragna":"Tests","silverwolf":"Code"},
                      evidence=[9,10])
        import json
        response=json.dumps(dict(summary="Observed agreement",agreement=proposal))
        self.host._dispatch_native_action=Mock()
        with patch.object(self.workers,"_send_locked",return_value=SimpleNamespace(text=response)) as send:
            result=self.workers.attend(self.host,event,0,project="native",repo="owner/native",
                claim=claim,idle=lambda:True)
        self.assertEqual(result,"Observed agreement")
        self.assertIn("Private agreement assessment",send.call_args.args[1])
        self.assertIn("never permission to execute",send.call_args.args[1])
        store.record_agreement_assessment.assert_called_once()
        self.assertEqual(store.record_agreement_assessment.call_args.args,(context,proposal))
        self.host._dispatch_native_action.assert_not_called()
        self.config.factory_shared_agreement=False
        store.agreement_context.reset_mock()
        with patch.object(self.workers,"_send_locked",return_value=SimpleNamespace(text=response)):
            self.workers.attend(self.host,event,0,project="native",repo="owner/native",
                claim=claim,idle=lambda:True)
        store.agreement_context.assert_not_called()
        store.record_agreement_assessment.assert_called_once()

    def test_idle_attention_rejects_busy_lane_stale_generation_and_wrong_repository(self):
        event=self.idle_fixture()
        claim=Mock(return_value=True)
        with patch.object(BrowserlessHTTPClient,"send") as send:
            with self.workers._chat_locks["coordinator"]:
                self.assertIsNone(self.workers.attend(self.host,event,0,project="native",
                    repo="owner/native",claim=claim,idle=lambda:True))
            self.assertIsNone(self.workers.attend(self.host,event,0,project="protected",
                repo="owner/protected",claim=claim,idle=lambda:True))
            self.assertIsNone(self.workers.attend(self.host,event,0,project="native",
                repo="owner/native",claim=claim,idle=lambda:False))
            self.control.stop()
            self.assertIsNone(self.workers.attend(self.host,event,0,project="native",
                repo="owner/native",claim=claim,idle=lambda:True))
            send.assert_not_called()
        claim.assert_not_called()

    def test_host_idle_attention_never_calls_personality_or_dispatches_work(self):
        event=self.idle_fixture()
        store=self.host.natural_collaboration
        store.pending_idle_attention=Mock(return_value=[event])
        store.claim_idle_attention=Mock(return_value=True)
        store.settle_idle_attention=Mock()
        self.host.api=Mock()
        self.host._dispatch_native_action=Mock()
        self.host._gateway_runtime.personality=Mock()
        with self.fake_send():
            AgentRelay._factory_idle_attention_once(self.host,0)
        self.assertEqual(len(self.calls),1)
        self.assertIs(self.calls[0][0],self.coordinator)
        store.claim_idle_attention.assert_called_once()
        store.settle_idle_attention.assert_called_once_with(event,returned=True)
        self.host.api.call.assert_not_called()
        self.host._dispatch_native_action.assert_not_called()
        self.host._gateway_runtime.personality.attend.assert_not_called()
        self.reserve()
        store.pending_idle_attention.reset_mock()
        AgentRelay._factory_idle_attention_once(self.host,0)
        store.pending_idle_attention.assert_not_called()

    def test_existing_chats_only_after_exact_durable_claim_and_work(self):
        admission=self.admit()
        self.assertIsNotNone(admission)
        with patch.object(BrowserlessHTTPClient,"send") as send:
            with self.assertRaises(ValueError):
                self.background(admission,1)
            send.assert_not_called()
        wid=self.reserve()
        worker=self.background(admission,wid)
        with self.fake_send():
            for lane,client in (("coordinator",self.coordinator),("developer",self.developer)):
                worker._turn(lane,client,"test",work_id=wid)
        self.assertEqual([c[2]["conversation"] for c in self.calls],["old-controller","old-developer"])
        self.assertFalse(self.claims.claim(self.source,self.decision.proposal_id))

    def test_continuous_coordinator_reuses_native_chats_and_verified_branch(self):
        import json
        from test_feedback_loop import ci_for, identity_for, route as verification_route
        h=self.host
        admission=self.admit()
        wid=self.reserve()
        h._background=Mock()
        h.control=self.control
        h.progress=None
        h.api=Mock()
        h.feedback_projects=frozenset()
        h.artifact_projects=frozenset()
        h.diagnostic_projects=frozenset()
        h.local_tests={}
        h.workspace_root=None
        h.config.work_max_rounds=1
        h.config.work_ci_verify=True
        h.config.work_ci_wait_seconds=0
        h._verification_capabilities=lambda project: {"cloud_ci":True,"local_presets":[]}
        h._gateway_runtime.projects={"protected":("owner/protected",55)}
        shas=["a"*40,"b"*40,"c"*40]
        coordinator=[
            dict(action="delegate",instruction="Implement the first part"),
            dict(action="delegate",instruction="Fix the failed check"),
            dict(action="delegate",instruction="Implement the remaining part"),
            dict(action="finish",message="Objective achieved; checks passed."),
        ]
        developer=[dict(status="ready",repository="owner/native",branch=self.branch,
            commit_sha=sha,summary="Work "+str(i),verification=verification_route())
            for i,sha in enumerate(shas)]
        original_fake=self.fake_send
        # Retain the fixture's exact native dispatch ACK/response identity checks.
        with original_fake():
            send=BrowserlessHTTPClient.send
            def fake(client,prompt,**kw):
                result=send(client,prompt,**kw)
                result.text=json.dumps((coordinator if client is self.coordinator else developer).pop(0))
                return result
            with patch.object(BrowserlessHTTPClient,"send",fake), \
                 patch("agent_relay.verify_remote_branch",return_value=True), \
                 patch("agent_relay.read_commit_identity",side_effect=[
                     identity_for(sha,shas[i-1] if i else None) for i,sha in enumerate(shas)]), \
                 patch("agent_relay.observe_ci",side_effect=[
                     ci_for(shas[0],"failed"),ci_for(shas[1],"passed"),ci_for(shas[2],"passed")]) as ci:
                AgentRelay._run_github_work(h,(wid,"native","implement feature"),
                    self.source.generation,branch=self.branch,human_request=self.request,
                    delegation="coordinated",native_admission=admission)
        self.assertEqual(coordinator,[])
        self.assertEqual(developer,[])
        self.assertEqual(ci.call_count,3)
        self.assertEqual([c[2]["conversation"] for c in self.calls],
                         ["old-controller","old-developer"]*3+["old-controller"])
        for i,call in enumerate([c for c in self.calls if c[0] is self.developer][1:]):
            self.assertIn(shas[i],call[1])
            self.assertIn(self.branch,call[1])
            self.assertIn("implement feature",call[1])
        snap=self.work.feedback_snapshot(wid)
        self.assertEqual(snap["status"],"completed")
        self.assertEqual(snap["stage"],3)
        self.assertEqual(snap["result"]["commit_sha"],shas[-1])
        self.assertEqual(snap["result"]["feedback"]["status"],"coordinator_finished")
        self.assertEqual(snap["result"]["feedback"]["commits"],shas)
        self.assertEqual(snap["result"]["coordinator_summary"],"Objective achieved; checks passed.")

    def test_owner_peer_forward_protected_alias_and_wrong_task_denied(self):
        for changes in ({"from":{"id":11,"is_bot":False}},
                        {"from":{"id":10,"is_bot":True}},{"forward_origin":{}},
                        {"reply_to_message":{}},{"text":self.request+" changed"}):
            self.assertIsNone(self.workers.authorize(self.host,self.observation,self.decision,
                self.source,{**self.message,**changes}))
        self.assertIsNone(self.workers.authorize(self.host,self.observation,
            replace(self.decision,project="protected",repository="owner/protected"),
            self.source,self.message))
        self.host._gateway_required_projects={"renamed":("OWNER/NATIVE",55)}
        self.assertIsNone(self.admit())

    def test_work_rebind_and_restart_deny_before_send(self):
        admission=self.admit()
        wid=self.reserve()
        worker=self.background(admission,wid)
        with patch.object(BrowserlessHTTPClient,"send") as send:
            for changes in ({"task":"other"},{"project":"protected"},{"generation":999}):
                with self.assertRaises(ValueError):
                    self.background(admission,wid,**changes)
            self.host.work=WorkState(str(self.root/"work.json"))
            with self.assertRaises(ValueError):
                worker._turn("developer",self.developer,"test",work_id=wid)
            send.assert_not_called()

    def test_stop_resume_missing_ack_wrong_chat_and_no_fallback(self):
        admission=self.admit()
        wid=self.reserve()
        worker=self.background(admission,wid)
        for opts in (dict(wrong=True),dict(no_ack=True),dict(stop_before_ack=True)):
            with self.fake_send(**opts),self.assertRaises(ValueError):
                worker._turn("developer",self.developer,"test",work_id=wid)
        self.assertEqual(len(self.calls),3)
        with patch.object(BrowserlessHTTPClient,"send") as send:
            with self.assertRaises(ValueError):
                worker._turn("developer",self.developer,"test",work_id=wid)
            send.assert_not_called()

    def test_real_host_admission_uses_existing_one_shot_dispatch(self):
        h=self.host
        h._background=Mock()
        h._native_worker_lock=Lock()
        h._shutdown=Event()
        h.control=self.control
        h.progress=None
        h._start_managed_thread=lambda thread:thread.run()
        h._run_github_work=Mock()
        reply=AgentRelay._dispatch_native_action(h,self.observation,self.decision,self.source,
            self.message,h.work_repos)
        self.assertIn("принята",reply)
        self.assertEqual(h._run_github_work.call_count,1)
        bound=h._run_github_work.call_args.kwargs["native_admission"]
        self.assertEqual(bound.source,self.source)
        self.assertEqual(bound.decision,self.decision)
        AgentRelay._dispatch_native_action(h,self.observation,self.decision,self.source,
            self.message,h.work_repos)
        self.assertEqual(h._run_github_work.call_count,1)

    def test_factory_natural_submission_preserves_owner_intention_and_deduplicates(self):
        from action_bridge import Observation, ObservationJournal
        h=self.host
        self.workers.factory_enabled=True
        h._background=Mock()
        h._native_worker_lock=Lock()
        h._shutdown=Event()
        h.control=self.control
        h.progress=None
        h.action_journal=ObservationJournal(str(self.root/"observations.json"))
        h._start_managed_thread=lambda thread:thread.run()
        h._run_github_work=Mock()
        h._evaluate_native=lambda *args,**kw:AgentRelay._evaluate_native(h,*args,**kw)
        h._dispatch_native_action=lambda *args,**kw:AgentRelay._dispatch_native_action(h,*args,**kw)
        request="@ragna продолжи разработку native по roadmap"
        msg={**self.message,"text":request}
        raw="Хорошо, передам фабрике.\n[[agentrelay_action]]\n"+__import__("json").dumps(
            dict(turn="token",project="native")
            )+"\n[[/agentrelay_action]]"
        personality=Mock()
        personality.reply.return_value=raw
        with patch("agent_relay.new_turn_token",return_value="token"):
            reply=AgentRelay._factory_personality_reply(h,personality,self.workers,msg,
                self.source.generation,1)
            self.assertIn("Хорошо, передам фабрике.",reply)
            self.assertIn("принята",reply)
            self.assertNotIn("agentrelay_action",reply)
            self.assertIsNone(AgentRelay._factory_personality_reply(h,personality,self.workers,msg,
                self.source.generation,1))
            personality.reply.return_value="Работа продолжается."
            self.assertEqual(AgentRelay._factory_personality_reply(h,personality,self.workers,
                {**msg,"text":"@ragna как дела?","message_id":7},self.source.generation,2),
                "Работа продолжается.")
        h._run_github_work.assert_called_once()
        self.assertEqual(h._run_github_work.call_args.args[0][2],request)
        admitted=h._run_github_work.call_args.kwargs["native_admission"]
        self.assertTrue(admitted.factory)
        self.assertEqual(admitted.request,request)
        self.config.factory_project_awareness=True
        h.collaboration=Mock()
        h.collaboration.factory_context.return_value=dict(agent="ragna",repository="owner/native",
            peers=["silverwolf"],threads=[],messages=[],received_cursor=0)
        worker=self.workers.background(h,admitted,work_id=1,project="native",repo="owner/native",
            task=request,generation=self.source.generation,branch=self.work.record["branch"],
            delegation="coordinated",human_request=request,permitted=lambda:True)
        self.assertIsNotNone(worker)
        saved=self.work.factory_activity_snapshot(1)
        self.assertEqual(saved["objective"],request)
        self.assertEqual(saved["source"]["request_sha256"],request_digest(request))
        self.assertEqual(saved["binding"]["branch"],self.work.record["branch"])
        self.assertNotIn("factory_activity",self.work.feedback_snapshot(1))
        with self.fake_send(),patch("collaboration_natural.factory_peer_awareness",return_value=dict(
                repository="owner/native",peers=[dict(agent="silverwolf",runtime_status="unknown",
                    open_surfaces=[dict(number=7,title_excerpt="Peer component")])],
                authority="none",dispatch_allowed=False)) as awareness:
            decision=worker._coordinator_turn(work_id=1,project="native",repo="owner/native",
                task=request,permitted=lambda:True,first=True)
        self.assertEqual(decision,("delegate","implement feature"))
        self.assertIn("observed_peer_activity",self.calls[-1][1])
        self.assertIn("not live Coordinator/Developer state",self.calls[-1][1])
        self.assertIn("Peer component",self.calls[-1][1])
        awareness.assert_called_once_with(h,"owner/native")
        h.collaboration.say.assert_not_called()
        row=self.work.factory_activity_snapshot(1)["lanes"]["coordinator"]
        self.assertEqual(row["phase"],"returned")
        self.assertEqual(row["dispatch"]["user_message_id"],"user")
        self.assertEqual(row["response"]["message_id"],"assistant")
        self.workers.factory_enabled=False
        with self.assertRaises(ValueError):
            self.workers.background(h,admitted,work_id=1,project="native",repo="owner/native",
                task=request,generation=self.source.generation,branch=self.work.record["branch"],
                delegation="coordinated",human_request=request,permitted=lambda:True)

    def test_owner_bound_contribution_reuses_native_route_and_fences_stale_turns(self):
        from action_bridge import Observation
        h=self.host
        h.control=self.control
        self.workers.factory_enabled=True
        self.config.factory_native_chat_activity=True
        self.config.factory_shared_agreement=True
        self.config.factory_distributed_development=True
        self.config.work_github_login="kymuco"
        request="@ragna implement our part https://github.com/owner/native/issues/3"
        msg={**self.message,"text":request}
        source=replace(self.source,request_sha256=request_digest(request))
        obs=Observation("", "proposed", True, "start_work",
                        dict(project="native",task=request,delegation="coordinated"))
        decision=evaluate(obs,source=source,authorized=True,generation_current=True,
            projects=h.work_repos,auto_projects=self.config.action_auto_projects,
            executor="github",work=self.work.admission_snapshot(),bound_card=None)
        admission=self.workers.authorize(h,obs,decision,source,msg,factory=True)
        self.assertIsNotNone(admission)
        self.assertIsNone(self.workers.authorize(h,obs,decision,source,
            {**msg,"from":{"id":10,"is_bot":True}},factory=True))
        self.assertTrue(self.claims.claim(source,decision.proposal_id))
        wid=self.work.start("native",branch=self.branch,proposal_id=decision.proposal_id,
            repository="owner/native",task=request,delegation="coordinated")
        assessment=dict(agent="ragna",peer="silverwolf",goal="Recovery",
                        responsibilities={"ragna":"Regression tests","silverwolf":"Implementation"},
                        number=3,context_sha256="a"*64)
        item=dict(assessment=assessment,authority="none",dispatch_allowed=False)
        natural=SimpleNamespace(repositories=("owner/native",),
            reserve_factory_contribution=Mock(return_value=item),
            factory_contribution_current=Mock(return_value=True))
        h.natural_collaboration=natural
        kwargs=dict(work_id=wid,project="native",repo="owner/native",task=request,
            generation=source.generation,branch=self.branch,delegation="coordinated",
            human_request=request,permitted=lambda:True)
        worker=self.workers.background(h,admission,**kwargs)
        self.assertEqual(self.work.record["factory_contribution"],"a"*64)
        natural.reserve_factory_contribution.assert_called_once()
        self.assertEqual(natural.reserve_factory_contribution.call_args.args[:3],
                         ("owner/native","issue",3))
        self.assertEqual(natural.reserve_factory_contribution.call_args.args[3]["request_sha256"],
                         request_digest(request))
        with self.fake_send():
            worker._turn("coordinator",self.coordinator,"test",work_id=wid)
        self.assertIn("Regression tests",self.calls[-1][1])
        self.assertIn("only authority",self.calls[-1][1])
        natural.factory_contribution_current.return_value=False
        with patch.object(BrowserlessHTTPClient,"send") as send:
            with self.assertRaises(ValueError):
                worker._turn("developer",self.developer,"test",work_id=wid)
            send.assert_not_called()
        self.config.factory_distributed_development=False
        with self.assertRaises(ValueError):
            self.workers.background(h,admission,**kwargs)
        restored=WorkState(str(self.root/"work.json"))
        self.assertEqual(restored.record["factory_contribution"],"a"*64)
        self.assertIsNone(restored.factory_recovery_snapshot()["continuation_base"])

    def autonomous_fixture(self):
        from factory_contribution import ContributionGrant
        h=self.host
        self.workers.factory_enabled=True
        self.config.factory_idle_attention=True
        self.config.factory_distributed_development=True
        self.config.factory_shared_agreement=True
        self.config.factory_native_chat_activity=True
        self.config.work_github_login="kymuco"
        grant=ContributionGrant("native","owner/native",99,"ragna",1,"silverwolf",2,
                                "kymuco","Improve recovery regression coverage")
        self.config.factory_autonomous_contributions=(grant,)
        h.control=self.control
        h._native_worker_lock=Lock()
        h._shutdown=Event()
        h._background=Mock()
        h._gateway_runtime.personality=Mock()
        assessment=dict(repository="owner/native",repository_id=99,number=3,surface_id=103,
            agent="ragna",peer="silverwolf",goal="Recovery",
            responsibilities={"ragna":"Regression tests","silverwolf":"Implementation"},
            context_sha256="a"*64)
        reservations=[]
        def reserve(repo,kind,number,binding,*,now,expected_context):
            self.assertEqual((repo,kind,number,expected_context),
                             ("owner/native","issue",3,"a"*64))
            if reservations:
                return None
            item=dict(assessment=assessment,binding=dict(binding),kind=kind,
                      authority="none",dispatch_allowed=False)
            reservations.append(item)
            return item
        h.natural_collaboration=SimpleNamespace(repositories=("owner/native",),
            agent="ragna",accounts={"ragna":1,"silverwolf":2},mention_login="kymuco",
            pending_idle_attention=Mock(return_value=[]),
            unclaimed_factory_contributions=Mock(return_value=[
                dict(assessment=assessment,kind="issue")]),
            reserve_factory_contribution=Mock(side_effect=reserve),
            factory_contribution_current=Mock(return_value=True))
        return grant,reservations

    def test_standing_offer_uses_exact_address_and_keeps_execution_host_owned(self):
        event=self.proactive_fixture()
        self.autonomous_fixture()
        self.config.collaboration_github_logins="ragna=kymuco,silverwolf=0xsilverwolf"
        with self.fake_send():
            self.workers.attend(self.host,event,0,project="native",repo="owner/native",
                claim=lambda:True,idle=lambda:True,proactive_offer=True)
        prompt=self.calls[-1][1]
        self.assertIn("MUST be @0xsilverwolf",prompt)
        self.assertIn("do not ask for another owner approval",prompt)
        self.assertIn("only Host may do so",prompt)
        self.assertIn("Do not start work",prompt)
        self.assertEqual(self.work.admission_snapshot()["status"],"idle")

    def test_independent_standing_assessment_is_read_only_and_scope_bound(self):
        import json
        grant,_=self.autonomous_fixture()
        natural=self.host.natural_collaboration
        context=dict(repository=grant.repository,number=3,surface_id=103)
        proposal=dict(goal="Recovery",responsibilities={"ragna":"Tests","silverwolf":"Code"},
                      evidence=[10,11])
        natural.pending_agreement_attempts=Mock(side_effect=[[context],[]])
        natural.claim_agreement_attempt=Mock(return_value=True)
        natural.agreement_attempt_current=Mock(return_value=True)
        natural.record_agreement_assessment=Mock(return_value=True)
        natural.settle_agreement_attempt=Mock()
        response=SimpleNamespace(text=json.dumps(dict(summary="Observed",agreement=proposal)))
        with patch.object(self.workers,"_send_locked",return_value=response) as send:
            self.assertTrue(self.workers.try_assess_agreement(self.host,0))
            self.assertFalse(self.workers.try_assess_agreement(self.host,0))
            self.assertEqual(send.call_count,1)
            self.assertIs(send.call_args.args[2],self.coordinator)
            self.assertIn("do not call tools",send.call_args.args[1])
            self.assertIn("never execution authority",send.call_args.args[1])
            natural.record_agreement_assessment.assert_called_once()
            self.assertEqual(natural.record_agreement_assessment.call_args.args,(context,proposal))
            natural.settle_agreement_attempt.assert_called_once_with(context,returned=True)
            self.config.factory_autonomous_contributions=()
            self.assertFalse(self.workers.try_assess_agreement(self.host,0))
            self.assertEqual(send.call_count,1)
        self.assertEqual(self.work.admission_snapshot()["status"],"idle")
        self.assertFalse(self.host._native_worker_lock.locked())

    def test_response_failure_reports_only_fixed_contract_code(self):
        from cognitive_response_contract import ContractError
        params=dict(model="gpt-6-2-thinking",reasoning_effort="high",conversation="old-controller")
        kwargs=dict(live=lambda:True,state=lambda *a,**k:None)
        with self.fake_send(wrong=True):
            with self.assertRaisesRegex(ContractError,"^trusted_native_response_identity$"):
                self.workers._send_locked("coordinator","test",self.coordinator,params,**kwargs)
        with patch.object(BrowserlessHTTPClient,"send",side_effect=ValueError("private payload")):
            with self.assertRaisesRegex(ValueError,"^trusted_native_response_unavailable$"):
                self.workers._send_locked("coordinator","test",self.coordinator,params,**kwargs)

    def test_resource_budget_fences_autonomous_transport_but_not_owner_lane(self):
        from factory_resource_management import ResourceLimits
        h=self.host
        grant,_=self.autonomous_fixture()
        self.config.factory_resource_management=True
        self.config.factory_global_turns=3
        self.config.factory_repository_turns=2
        self.config.factory_parallel_children=1
        natural=h.natural_collaboration
        natural.reserve_factory_resource=Mock(side_effect=[True,False])
        natural.factory_resource_usage=Mock(return_value=dict(global_used=2,repository_used=1))
        args=("coordinator","test",self.coordinator,{})
        kw=dict(live=lambda:True,state=lambda *a,**k:None)
        with patch.object(self.workers,"_send_locked",return_value="response") as send:
            self.assertEqual(self.workers._budgeted_send(h,0,grant.repository,*args,**kw),"response")
            with self.assertRaises(ValueError):
                self.workers._budgeted_send(h,0,grant.repository,*args,**kw)
            self.assertEqual(send.call_count,1)
            # Existing direct owner transport remains outside this budget.
            self.workers._send_locked(*args,**kw)
            self.assertEqual(send.call_count,2)
            self.config.factory_resource_management=False
            self.assertEqual(self.workers._budgeted_send(h,0,grant.repository,*args,**kw),"response")
            self.assertEqual(send.call_count,3)
        self.assertEqual(natural.reserve_factory_resource.call_count,2)
        self.assertEqual(natural.reserve_factory_resource.call_args.args,
            (grant.repository,"coordinator",ResourceLimits(3,2,1)))
        self.config.factory_resource_management=True
        self.assertTrue(self.workers.resource_available(h,grant.repository))
        self.assertFalse(self.workers.resource_available(h,grant.repository,needed=2))
        with patch("gateway_trusted_workers.monotonic",return_value=100):
            self.assertFalse(self.workers.owner_grace_active(h))
            self.workers.note_owner_request(h)
            self.assertTrue(self.workers.owner_grace_active(h))
        with patch("gateway_trusted_workers.monotonic",return_value=160):
            self.assertFalse(self.workers.owner_grace_active(h))

    def test_project_initiative_has_two_coordinator_turns_and_no_write_replay(self):
        import json
        h=self.host
        grant,_=self.autonomous_fixture()
        self.config.factory_project_ownership=True
        self.config.factory_project_initiatives=True
        self.config.factory_proactive_assistance=True
        self.config.factory_idle_native_response=True
        natural=h.natural_collaboration
        head=("refs/heads/main","a"*40)
        last=dict(agenda=dict(summary="Gap",priorities=[dict(category="verification",
            objective="Recovery coverage",reason="Gap",evidence=["default_head"],
            next_check="Inspect tests")]),observed_at=100)
        records=[]
        natural.project_agenda_record=Mock(return_value=dict(phase="reported",
            grant_sha256=grant.digest,last_agenda=last))
        natural.initiative_record=Mock(side_effect=lambda g:records[-1] if records else None)
        natural.observe_initiative=Mock(return_value=None)
        def reserve(g,base,generation,*,now):
            self.assertEqual((g,base,generation),(grant,head,0))
            item=dict(phase="planning_reserved_unknown",reserved_at=now,head=list(head),
                generation=generation,agenda=last)
            records.append(item)
            return item
        def advance(g,item,phase,*,now,value=None):
            self.assertEqual(records[-1],item)
            result=dict(item,phase=phase)
            if phase=="drafted":
                result.update(title=value["title"],body="Exact public body")
            records.append(result)
            return result
        natural.reserve_initiative=Mock(side_effect=reserve)
        natural.advance_initiative=Mock(side_effect=advance)
        natural.initiative_current=Mock(side_effect=lambda g,item,**kw:records[-1]==item)
        draft=dict(decision="propose",priority_index=0,title="Recovery coverage",
            objective="Inspect a recovery gap",criteria=["Reproduce defect"])
        def send(lane,prompt,client,params,*,live,state):
            self.assertTrue(live())
            self.assertEqual(lane,"coordinator")
            self.assertIs(client,self.coordinator)
            self.calls.append((client,prompt))
            return SimpleNamespace(text=json.dumps(draft) if len(self.calls)==1 else "Created")
        with patch("gateway_trusted_workers.time",return_value=100), \
                patch.object(self.workers,"_send_locked",side_effect=send), \
                patch("github_work.remote_default_base",return_value=head):
            self.assertTrue(self.workers.try_project_initiative(h,0))
            self.assertEqual(records[-1]["phase"],"publication_reserved_unknown")
            self.assertEqual(len(self.calls),2)
            self.assertIn("No publication",self.calls[0][1])
            self.assertIn("Exact public body",self.calls[1][1])
            self.assertFalse(self.workers.try_project_initiative(h,0))
            self.assertEqual(len(self.calls),2)
            natural.observe_initiative.assert_called_once()
            self.config.factory_project_initiatives=False
            self.assertFalse(self.workers.try_project_initiative(h,0))
        self.assertFalse(h._native_worker_lock.locked())
        self.assertEqual(self.work.admission_snapshot()["status"],"idle")

    def test_project_ownership_reviews_without_event_and_never_dispatches(self):
        import json
        h=self.host
        grant,_=self.autonomous_fixture()
        self.config.factory_project_ownership=True
        natural=h.natural_collaboration
        head=("refs/heads/main","a"*40)
        snapshot=dict(default_ref=head[0],default_sha=head[1],surfaces=[],
                      collective_observations=[],authority="none")
        records=[]
        natural.project_agenda_record=Mock(side_effect=lambda g:records[-1] if records else None)
        natural.project_agenda_snapshot=Mock(return_value=snapshot)
        def reserve(g,s,gen,*,now):
            self.assertEqual((g,s,gen),(grant,snapshot,0))
            record=dict(reserved_at=now,snapshot=s,last_agenda=None,phase="reserved_unknown")
            records.append(record)
            return record
        natural.reserve_project_agenda=Mock(side_effect=reserve)
        natural.project_agenda_current=Mock(side_effect=lambda g,i,**kw:records[-1]==i)
        natural.settle_project_agenda=Mock(return_value=True)
        value=dict(summary="Inspect current recovery coverage",priorities=[])
        def send(lane,prompt,client,params,*,live,state):
            self.assertTrue(live())
            self.assertEqual(lane,"coordinator")
            self.assertIn("Never write",prompt)
            self.assertIn(grant.goal,prompt)
            self.calls.append((client,prompt))
            return SimpleNamespace(text=json.dumps(value))
        with patch.object(self.workers,"_send_locked",side_effect=send), \
                patch("github_work.remote_default_base",return_value=head) as remote:
            self.assertTrue(self.workers.try_project_ownership(h,0))
            self.assertEqual(len(self.calls),1)
            self.assertIs(self.calls[0][0],self.coordinator)
            natural.settle_project_agenda.assert_called_once()
            self.assertFalse(self.workers.try_project_ownership(h,0))
            self.assertEqual(remote.call_count,2)
            self.config.factory_project_ownership=False
            self.assertFalse(self.workers.try_project_ownership(h,0))
            self.assertEqual(len(self.calls),1)
        self.assertFalse(h._native_worker_lock.locked())
        self.assertEqual(self.work.admission_snapshot()["status"],"idle")

    def test_autonomous_contribution_admits_without_human_source_and_fences_revocation(self):
        import sqlite3
        from contextlib import closing
        from factory_contribution import AutonomousContribution
        h=self.host
        grant,reservations=self.autonomous_fixture()
        def runner(payload,generation,**kw):
            wid,project,task=payload
            admitted=kw["native_admission"]
            self.assertIs(type(admitted),AutonomousContribution)
            self.assertEqual(task,grant.goal)
            self.assertEqual(kw["human_request"],grant.goal)
            self.assertTrue(self.workers.autonomous_scope(h,admitted))
            saved=self.work.factory_activity_snapshot(wid)
            self.assertEqual(saved["schema"],"agentrelay.factory-contribution-activity.v1")
            self.assertEqual(saved["source"]["grant_sha256"],grant.digest)
            self.assertNotIn("message_id",saved["source"])
            self.assertNotIn("user_id",saved["source"])
            worker=self.workers.background(h,admitted,work_id=wid,project=project,
                repo=grant.repository,task=task,generation=generation,branch=kw["branch"],
                delegation="coordinated",human_request=task,permitted=lambda:True)
            with self.fake_send():
                worker._turn("coordinator",self.coordinator,"test",work_id=wid)
            self.assertIn("standing owner objective",self.calls[-1][1])
            self.assertIn("Regression tests",self.calls[-1][1])
            # Revoked scope must stop the next Developer request even if
            # the natural observation still matches.
            self.config.factory_autonomous_contributions=()
            with patch.object(BrowserlessHTTPClient,"send") as send:
                with self.assertRaises(ValueError):
                    worker._turn("developer",self.developer,"test",work_id=wid)
                send.assert_not_called()
        h._run_github_work=Mock(side_effect=runner)
        AgentRelay._factory_idle_attention_once(h,0)
        h._run_github_work.assert_called_once()
        self.assertEqual(len(reservations),1)
        self.assertEqual(self.work.admission_snapshot()["status"],"needs_review")
        self.assertFalse(h._native_worker_lock.locked())
        h._gateway_runtime.personality.reply.assert_not_called()
        with closing(sqlite3.connect(self.claims.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM action_claims").fetchone()[0],0)
        self.config.factory_autonomous_contributions=(grant,)
        self.assertFalse(self.workers.try_autonomous_contribution(h,0))
        h._run_github_work.assert_called_once()
        restored=WorkState(str(self.root/"work.json"))
        self.assertEqual(restored.factory_activity_snapshot(1)["source"]["grant_sha256"],grant.digest)
        self.assertIsNone(restored.factory_recovery_snapshot())

    def test_autonomous_contribution_denies_missing_wrong_or_stopped_grant(self):
        h=self.host
        grant,reservations=self.autonomous_fixture()
        h._run_github_work=Mock()
        for grants in ((),(replace(grant,peer_account_id=42),),
                       (replace(grant,repository="owner/protected",project="protected"),)):
            self.config.factory_autonomous_contributions=grants
            self.assertFalse(self.workers.try_autonomous_contribution(h,0))
        self.config.factory_autonomous_contributions=(grant,)
        self.control.stop()
        self.assertFalse(self.workers.try_autonomous_contribution(h,0))
        h._run_github_work.assert_not_called()
        self.assertEqual(reservations,[])
        self.assertEqual(self.work.admission_snapshot()["status"],"idle")

    def test_autonomous_grant_parser_rejects_duplicate_and_bad_identity(self):
        import json
        from dataclasses import asdict
        from factory_contribution import parse_grants
        grant,_=self.autonomous_fixture()
        row=asdict(grant)
        self.assertEqual(parse_grants(json.dumps([row])),(grant,))
        self.assertEqual(parse_grants("[]"),())
        for value in ([row,row],[{**row,"peer_account_id":True}],
                      [{**row,"goal":"/execute"}],[{**row,"extra":"unknown"}],
                      [None]):
            with self.assertRaises(ValueError):
                parse_grants(json.dumps(value))
        with self.assertRaises(ValueError):
            parse_grants('[{"project":"native","project":"other"}]')

    def test_completed_autonomous_result_publication_is_one_shot_and_uses_exact_links(self):
        h=self.host
        grant,_=self.autonomous_fixture()
        self.config.factory_result_exchange=True
        self.config.work_ci_verify=True
        sha="c"*40
        def ci(repo,branch,commit,**kw):
            return dict(commit_sha=commit,status="passed",run_count=1,run_ids=[42],
                observed_at="2026-12-04T00:01:00+00:00")
        def runner(payload,generation,**kw):
            wid,project,task=payload
            self.assertEqual(self.work.finalize(wid,"completed",1,"verified",
                result=dict(repository=grant.repository,branch=kw["branch"],
                    commit_sha=sha,developer_status="ready",remote_verified=True,
                    ci=ci(grant.repository,kw["branch"],sha))),"completed")
        h._run_github_work=Mock(side_effect=runner)
        natural=h.natural_collaboration
        natural.reserve_result_publication=Mock(side_effect=lambda *args,**kw:
            {} if natural.reserve_result_publication.call_count==1 else None)
        # The reservation must be non-null; a returned native report is not
        # interpreted as independently verified publication.
        with self.fake_send(),patch("github_work.verify_remote_branch",return_value=True), \
                patch("github_ci.observe_ci",side_effect=ci):
            self.assertTrue(self.workers.try_autonomous_contribution(h,0))
            admitted=h._run_github_work.call_args.kwargs["native_admission"]
            self.assertIsNone(self.workers.publish_contribution_result(h,admitted,0))
        self.assertEqual(len(self.calls),1)
        self.assertIn("https://github.com/owner/native/issues/3",self.calls[0][1])
        self.assertIn("https://github.com/owner/native/commit/"+sha,self.calls[0][1])
        self.assertIn("Do not edit or comment",self.calls[0][1])
        self.assertEqual(self.work.admission_snapshot()["status"],"completed")
        self.assertFalse(h._native_worker_lock.locked())

    def test_result_review_rechecks_heads_ci_and_uses_coordinator_only(self):
        h=self.host
        grant,_=self.autonomous_fixture()
        self.config.factory_result_exchange=True
        self.config.work_ci_verify=True
        local=dict(branch="agentrelay/bot-5/"+"a"*32,commit_sha="c"*40)
        peer=dict(branch="agentrelay/bot-6/"+"b"*32,commit_sha="d"*40,number=4)
        pair=dict(local=dict(result=local,reservation=dict(assessment=dict(
            goal="Recovery",responsibilities={"ragna":"Tests","silverwolf":"Code"}))),
            peer_claim=peer)
        evidence=dict(local=local,peer=peer)
        natural=h.natural_collaboration
        natural.result_candidates=Mock(return_value=[pair])
        natural.reserve_result_review=Mock(return_value=evidence)
        natural.result_review_current=Mock(return_value=True)
        natural.settle_result_review=Mock(return_value=True)
        def ci(repo,branch,sha,**kw):
            self.assertTrue(kw["permitted"]())
            return dict(commit_sha=sha,status="passed",run_count=1,run_ids=[42],
                observed_at="2026-12-04T00:01:00+00:00")
        h._run_github_work=Mock()
        with patch("github_work.verify_remote_branch",return_value=False),patch("github_ci.observe_ci") as check:
            self.assertFalse(self.workers.try_review_contribution_results(h,0))
            check.assert_not_called()
        natural.reserve_result_review.assert_not_called()
        with self.fake_send(),patch("github_work.verify_remote_branch",return_value=True) as heads, \
                patch("github_ci.observe_ci",side_effect=ci) as checks:
            self.assertTrue(self.workers.try_review_contribution_results(h,0))
        self.assertEqual(heads.call_count,6)
        self.assertEqual(checks.call_count,2)
        self.assertEqual(len(self.calls),1)
        self.assertIs(self.calls[0][0],self.coordinator)
        self.assertIn("No writes",self.calls[0][1])
        self.assertIn(local["commit_sha"],self.calls[0][1])
        self.assertIn(peer["commit_sha"],self.calls[0][1])
        natural.settle_result_review.assert_called_once()
        h._run_github_work.assert_not_called()
        h._gateway_runtime.personality.reply.assert_not_called()
        self.assertFalse(h._native_worker_lock.locked())

    def test_isolated_integration_pending_ci_resumes_read_only_and_notifies_once(self):
        import json
        from factory_result_integration import integration_plan
        h=self.host
        grant,_=self.autonomous_fixture()
        self.config.factory_result_exchange=True
        self.config.factory_result_integration=True
        self.config.work_ci_verify=True
        a=dict(repository=grant.repository,repository_id=99,surface_id=103,number=3,
               agent=grant.agent,peer=grant.peer)
        review=dict(status="review_reported",summary="Combine the changes",
            pair=dict(local=dict(grant_sha256=grant.digest,reservation=dict(assessment=a,kind="issue")),
                      peer_claim=dict(number=4)),
            local=dict(branch="agentrelay/bot-5/"+"a"*32,commit_sha="c"*40),
            peer=dict(branch="agentrelay/bot-6/"+"b"*32,commit_sha="d"*40))
        plan=integration_plan(review,grant,5,0)
        self.assertIsNotNone(plan)
        natural=h.natural_collaboration
        records=[]
        def candidates(*args,**kw):
            if records and records[-1]["phase"] not in ("submitted","verified"):
                return []
            return [dict(review=review,integration=records[-1] if records else None)]
        def reserve(*args,**kw):
            self.assertFalse(records)
            item=dict(plan=plan,review=review,phase="reserved_unknown")
            records.append(item)
            return item
        def advance(item,phase,*,now,**kw):
            self.assertEqual(records[-1],item)
            result=dict(item,phase=phase,**kw)
            records.append(result)
            return result
        natural.integration_candidates=Mock(side_effect=candidates)
        natural.reserve_integration=Mock(side_effect=reserve)
        natural.integration_current=Mock(side_effect=lambda item,**kw:records[-1]==item)
        natural.advance_integration=Mock(side_effect=advance)
        sha="e"*40
        ready=False
        def ci(repo,branch,commit,**kw):
            return dict(commit_sha=commit,status="pending" if commit==sha and not ready else "passed",
                run_count=1,run_ids=[42],observed_at="2026-12-04T00:01:00+00:00")
        def send(lane,prompt,client,params,*,live,state):
            self.assertTrue(live())
            self.calls.append((client,prompt))
            if lane=="developer":
                return SimpleNamespace(text=json.dumps(dict(status="ready",repository=grant.repository,
                    branch=plan["branch"],commit_sha=sha,summary="Integrated")))
            return SimpleNamespace(text="Announced")
        with patch.object(self.workers,"_send_locked",side_effect=send), \
                patch("github_work.verify_remote_branch",return_value=True), \
                patch("github_work.remote_branch_absent",return_value=True), \
                patch("feedback_loop.read_commit_identity",return_value=dict(
                    sha=sha,tree="f"*40,parents=plan["parents"])), \
                patch("github_ci.observe_ci",side_effect=ci):
            self.workers.try_integrate_contribution_results(h,0)
            self.assertEqual(records[-1]["phase"],"submitted")
            self.assertEqual(len(self.calls),1)
            self.assertIs(self.calls[0][0],self.developer)
            ready=True
            self.assertTrue(self.workers.try_integrate_contribution_results(h,0))
            self.assertEqual(records[-1]["phase"],"notification_reserved_unknown")
            self.assertEqual(len(self.calls),2)
            self.assertIs(self.calls[1][0],self.coordinator)
            self.assertIn(sha,self.calls[1][1])
            self.assertFalse(self.workers.try_integrate_contribution_results(h,0))
            self.assertEqual(len(self.calls),2)
        self.assertFalse(h._native_worker_lock.locked())
        self.assertEqual(self.work.admission_snapshot()["status"],"idle")

    def test_collective_repair_dispatch_once_then_read_only_ci_and_handoff(self):
        import json
        from factory_collective_revision import revision_plan
        h=self.host
        grant,_=self.autonomous_fixture()
        self.config.factory_result_exchange=True
        self.config.factory_result_integration=True
        self.config.factory_collective_decisions=True
        self.config.factory_collective_revision=True
        self.config.work_ci_verify=True
        old_sha,new_sha="e"*40,"9"*40
        old_identity=dict(sha=old_sha,tree="f"*40,parents=["c"*40,"d"*40])
        new_identity=dict(sha=new_sha,tree="8"*40,parents=[old_sha])
        old=dict(branch="agentrelay/bot-5/"+"e"*32,commit_sha=old_sha,
            parents=old_identity["parents"],number=7,remote_id=107,author_account_id=1)
        review=dict(local=dict(branch="agentrelay/bot-5/"+"a"*32,commit_sha="c"*40),
            peer=dict(branch="agentrelay/bot-6/"+"b"*32,commit_sha="d"*40),
            pair=dict(local=dict(reservation=dict(assessment=dict(number=3),kind="issue"))))
        basis=dict(candidate=old,ballots={"1":dict(assessment=dict(verdict="accept",reason="OK")),
            "2":dict(assessment=dict(verdict="revise",reason="Missing regression test"))})
        context=dict(review=review,candidate=old)
        plan=revision_plan(grant,context,basis,5,0)
        self.assertIsNotNone(plan)
        natural=h.natural_collaboration
        records=[]
        def candidates(*args,**kw):
            if records and records[-1]["phase"] not in ("submitted","verified"):
                return []
            return [dict(context=context,basis=basis,record=dict(generation=0,identity=old_identity),
                         repair=records[-1] if records else None)]
        def reserve(*args,**kw):
            self.assertFalse(records)
            item=dict(plan=plan,basis=basis,review=review,phase="reserved_unknown")
            records.append(item)
            return item
        def advance(g,item,phase,*,now,**kw):
            self.assertEqual(records[-1],item)
            result=dict(item,phase=phase,**kw)
            records.append(result)
            return result
        natural.revision_candidates=Mock(side_effect=candidates)
        natural.reserve_repair=Mock(side_effect=reserve)
        natural.repair_current=Mock(side_effect=lambda g,item,**kw:records[-1]==item)
        natural.advance_repair=Mock(side_effect=advance)
        ready=False
        def ci(repo,branch,commit,**kw):
            return dict(commit_sha=commit,status="pending" if commit==new_sha and not ready else "passed",
                run_count=1,run_ids=[42],observed_at="2026-12-04T00:01:00+00:00")
        def send(lane,prompt,client,params,*,live,state):
            self.assertTrue(live())
            self.calls.append((client,prompt))
            if lane=="developer":
                self.assertIn("Missing regression test",prompt)
                return SimpleNamespace(text=json.dumps(dict(status="ready",repository=grant.repository,
                    branch=plan["branch"],commit_sha=new_sha,summary="Corrected")))
            return SimpleNamespace(text="Announced")
        with patch.object(self.workers,"_send_locked",side_effect=send), \
                patch("github_work.verify_remote_branch",return_value=True), \
                patch("github_work.remote_branch_absent",return_value=True), \
                patch("feedback_loop.read_commit_identity",
                      side_effect=lambda repo,sha,**kw:old_identity if sha==old_sha else new_identity), \
                patch("github_ci.observe_ci",side_effect=ci):
            self.workers.try_collective_repair(h,0)
            self.assertEqual(records[-1]["phase"],"submitted")
            self.assertEqual(len(self.calls),1)
            self.assertIs(self.calls[0][0],self.developer)
            ready=True
            self.assertTrue(self.workers.try_collective_repair(h,0))
            self.assertEqual(records[-1]["phase"],"notification_reserved_unknown")
            self.assertEqual(len(self.calls),2)
            self.assertIs(self.calls[1][0],self.coordinator)
            self.assertIn(new_sha,self.calls[1][1])
            self.assertIn(old_sha,self.calls[1][1])
            self.assertFalse(self.workers.try_collective_repair(h,0))
            self.assertEqual(len(self.calls),2)
        self.assertFalse(h._native_worker_lock.locked())

    def test_collective_decision_uses_two_coordinator_turns_and_never_replays_ballot(self):
        import json
        h=self.host
        grant,_=self.autonomous_fixture()
        self.config.factory_result_exchange=True
        self.config.factory_result_integration=True
        self.config.factory_collective_decisions=True
        self.config.work_ci_verify=True
        sha="e"*40
        identity=dict(sha=sha,tree="f"*40,parents=["c"*40,"d"*40])
        candidate=dict(branch="agentrelay/bot-5/"+"e"*32,commit_sha=sha,
            parents=identity["parents"],number=7,remote_id=107,author_account_id=1)
        review=dict(local=dict(branch="agentrelay/bot-5/"+"a"*32,commit_sha="c"*40),
            peer=dict(branch="agentrelay/bot-6/"+"b"*32,commit_sha="d"*40),
            pair=dict(local=dict(reservation=dict(assessment=dict(goal="Recovery",
                responsibilities={"ragna":"Tests","silverwolf":"Code"})))))
        context=dict(candidate=candidate,review=review,discussion_blocked=False,ballots={})
        natural=h.natural_collaboration
        records=[]
        natural.collective_candidates=Mock(side_effect=lambda *a,**kw:[context])
        natural.collective_record=Mock(side_effect=lambda *a,**kw:records[-1] if records else None)
        def reserve(g,c,i,ci,gen,**kw):
            item=dict(candidate=candidate,review=review,grant_sha256=grant.digest,
                generation=gen,phase="assessment_reserved_unknown",identity=i)
            records.append(item)
            return item
        def advance(g,c,item,phase,**kw):
            self.assertEqual(records[-1],item)
            item=dict(item,phase=phase)
            if phase=="assessed":
                item["assessment"]=kw["value"]
            records.append(item)
            return item
        natural.reserve_collective_assessment=Mock(side_effect=reserve)
        natural.advance_collective=Mock(side_effect=advance)
        natural.collective_current=Mock(side_effect=lambda g,c,item,**kw:records[-1]==item)
        natural.observe_collective_decision=Mock(return_value={"status":"awaiting_votes"})
        value=dict(verdict="accept",reason="Both contributions preserved.")
        def send(lane,prompt,client,params,*,live,state):
            self.assertTrue(live())
            self.assertEqual(lane,"coordinator")
            self.calls.append((client,prompt))
            return SimpleNamespace(text=json.dumps(value) if len(self.calls)==1 else "Published")
        ci=dict(commit_sha=sha,status="passed",run_count=1,run_ids=[42],
                observed_at="2026-12-04T00:01:00+00:00")
        with patch.object(self.workers,"_send_locked",side_effect=send), \
                patch("github_work.verify_remote_branch",return_value=True), \
                patch("feedback_loop.read_commit_identity",return_value=identity), \
                patch("github_ci.observe_ci",return_value=ci):
            self.assertTrue(self.workers.try_collective_decision(h,0))
            self.assertEqual(records[-1]["phase"],"publication_reserved_unknown")
            self.assertEqual(len(self.calls),2)
            self.assertIn("No writes",self.calls[0][1])
            self.assertIn("I accept this integration candidate.",self.calls[1][1])
            self.assertTrue(self.workers.try_collective_decision(h,0))
            natural.observe_collective_decision.assert_called_once()
            self.assertEqual(len(self.calls),2)
        self.assertFalse(h._native_worker_lock.locked())

    def recovery_fixture(self):
        from dataclasses import asdict
        from action_policy import request_digest
        self.workers.factory_enabled=True
        self.config.factory_native_chat_activity=True
        self.config.factory_recovery=True
        self.config.work_github_login="kymuco"
        self.host.control=self.control
        goal="Implement feature with exact original goal"
        self.source=replace(self.source,request_sha256=request_digest(goal))
        self.assertTrue(self.claims.claim(self.source,self.decision.proposal_id))
        wid=self.work.start("native",branch=self.branch,proposal_id=self.decision.proposal_id,
            repository="owner/native",task=goal,delegation="coordinated")
        self.assertTrue(self.work.bind_factory_activity(wid,goal,asdict(self.source)))
        seq=self.work.reserve_factory_turn(wid,"coordinator","a"*64,"old-controller")
        self.assertTrue(self.work.checkpoint_factory_turn(wid,"coordinator",seq,"acknowledged",
            dict(conversation_id="old-controller",parent_message_id="parent",user_message_id="user",temporary=False)))
        child=dict(lane="developer-01",task="Independent part",
                   branch=self.branch+"-p-"+"1"*12,base_sha="a"*40)
        self.assertTrue(self.work.assign_factory_child(wid,child))
        self.host.work=WorkState(str(self.root/"work.json"))
        return wid,goal

    def test_recovery_assesses_once_in_same_coordinator_without_new_work(self):
        wid,goal=self.recovery_fixture()
        self.host._gateway_runtime.personality=Mock()
        with self.fake_send(),patch("github_work.remote_branch_absent",return_value=True), \
             patch("github_work.observe_child_heads",return_value={
                 self.branch+"-p-"+"1"*12:dict(status="present",head="b"*40)}) as observe:
            result=self.workers.recover_activity(self.host,0)
            observe.assert_called_once()
            self.assertTrue(result)
            self.assertIsNone(self.workers.recover_activity(self.host,0))
        self.assertEqual(len(self.calls),1)
        self.assertIs(self.calls[0][0],self.coordinator)
        prompt=self.calls[0][1]
        self.assertIn(goal,prompt)
        self.assertIn("absent_at_check",prompt)
        self.assertIn("Independent part",prompt)
        self.assertIn(self.branch+"-p-"+"1"*12,prompt)
        self.assertIn('"head": "'+"b"*40+'"',prompt)
        self.assertIn("No writes, delegation",prompt)
        self.assertIn('"phase": "unknown"',prompt)
        self.assertEqual(self.host.work.feedback_snapshot(wid)["status"],"interrupted")
        self.assertEqual(self.host.work.factory_recovery_snapshot()["recovery"]["phase"],"returned")
        self.host._gateway_runtime.personality.reply.assert_not_called()

    def test_recovery_denies_revoked_scope_and_changed_generation(self):
        wid,_=self.recovery_fixture()
        with patch.object(BrowserlessHTTPClient,"send") as send:
            self.config.work_allowed_user_ids=frozenset()
            self.assertIsNone(self.workers.recover_activity(self.host,0))
            self.config.work_allowed_user_ids=frozenset({10})
            self.control.stop()
            self.control.resume()
            self.assertIsNone(self.workers.recover_activity(self.host,self.control.generation()))
            send.assert_not_called()
        self.assertIsNone(self.host.work.factory_recovery_snapshot()["recovery"])

    def test_recovered_successor_uses_same_branch_and_existing_chats(self):
        import json
        from dataclasses import asdict
        from test_feedback_loop import identity_for
        self.workers.factory_enabled=True
        self.config.factory_native_chat_activity=True
        self.config.factory_recovery=True
        self.config.factory_continuation=True
        self.config.work_github_login="kymuco"
        self.host.control=self.control
        goal="Implement complete feature"
        self.source=replace(self.source,request_sha256=request_digest(goal))
        self.assertTrue(self.claims.claim(self.source,self.decision.proposal_id))
        wid=self.work.start("native",branch=self.branch,proposal_id=self.decision.proposal_id,
            repository="owner/native",task=goal,delegation="coordinated")
        self.work.bind_factory_activity(wid,goal,asdict(self.source))
        for lane in ("coordinator","developer"):
            cid=self.registry.get(lane)
            seq=self.work.reserve_factory_turn(wid,lane,"a"*64,cid)
            self.work.checkpoint_factory_turn(wid,lane,seq,"acknowledged",dict(
                conversation_id=cid,parent_message_id="p",user_message_id="u",temporary=False))
            self.work.checkpoint_factory_turn(wid,lane,seq,"returned",dict(
                conversation_id=cid,message_id="answer",text_sha256="b"*64))
        self.work.checkpoint_result(wid,dict(delegation="coordinated",developer_status="ready",
            repository="owner/native",branch=self.branch,commit_sha="a"*40,remote_verified=True))
        self.host.work=WorkState(str(self.root/"work.json"))
        self.host.work.claim_factory_recovery(wid,2,0)
        self.host.work.settle_factory_recovery(wid,2,"Remaining source task")
        with patch.object(self.workers,"_send_locked") as send, \
             patch("github_work.verify_remote_branch",return_value=False):
            self.assertIsNone(self.workers.continue_recovered_activity(self.host,0))
            send.assert_not_called()
        self.assertEqual(self.host.work.feedback_snapshot(wid)["status"],"interrupted")
        with patch.object(self.workers,"_send_locked") as send, \
             patch("github_work.verify_remote_branch",return_value=True), \
             patch("feedback_loop.read_commit_identity",side_effect=lambda repo,sha,**kw:
                 dict(sha=sha,tree=sha,parents=["a"*40])):
            send.side_effect=[SimpleNamespace(text='{"action":"delegate","instruction":"Remaining task"}'),
                SimpleNamespace(text=json.dumps(dict(status="ready",repository="owner/native",
                    branch=self.branch,commit_sha="c"*40,summary="Implemented")))]
            result=self.workers.continue_recovered_activity(self.host,0)
            self.assertEqual(result,"c"*40)
            self.assertIsNone(self.workers.continue_recovered_activity(self.host,0))
        self.assertEqual([call.args[0] for call in send.call_args_list],["coordinator","developer"])
        self.assertIn(goal,send.call_args_list[1].args[1])
        self.assertIn(self.branch,send.call_args_list[1].args[1])
        self.assertIn("a"*40,send.call_args_list[1].args[1])
        self.assertEqual(self.host.work.feedback_snapshot(wid)["status"],"needs_review")
        self.assertEqual(self.host.work.feedback_snapshot(wid)["result"]["commit_sha"],"c"*40)

    def test_continuous_recovered_successors_follow_verified_heads_then_finish(self):
        import json
        from dataclasses import asdict
        self.workers.factory_enabled=True
        self.config.factory_native_chat_activity=True
        self.config.factory_recovery=True
        self.config.factory_continuation=True
        self.config.factory_continuous=True
        self.config.work_ci_verify=True
        self.config.work_ci_wait_seconds=0
        self.config.work_github_login="kymuco"
        self.host.control=self.control
        goal="Implement complete feature"
        self.source=replace(self.source,request_sha256=request_digest(goal))
        self.assertTrue(self.claims.claim(self.source,self.decision.proposal_id))
        wid=self.work.start("native",branch=self.branch,proposal_id=self.decision.proposal_id,
            repository="owner/native",task=goal,delegation="coordinated")
        self.work.bind_factory_activity(wid,goal,asdict(self.source))
        for lane in ("coordinator","developer"):
            cid=self.registry.get(lane)
            seq=self.work.reserve_factory_turn(wid,lane,"a"*64,cid)
            self.work.checkpoint_factory_turn(wid,lane,seq,"acknowledged",dict(
                conversation_id=cid,parent_message_id="p",user_message_id="u",temporary=False))
            self.work.checkpoint_factory_turn(wid,lane,seq,"returned",dict(
                conversation_id=cid,message_id="answer",text_sha256="b"*64))
        self.work.checkpoint_result(wid,dict(delegation="coordinated",developer_status="ready",
            repository="owner/native",branch=self.branch,commit_sha="a"*40,remote_verified=True))
        self.host.work=WorkState(str(self.root/"work.json"))
        self.host.work.claim_factory_recovery(wid,2,0)
        self.host.work.settle_factory_recovery(wid,2,"Two remaining tasks")
        def response_for(sha):
            return SimpleNamespace(text=json.dumps(dict(status="ready",repository="owner/native",
                branch=self.branch,commit_sha=sha,summary="Implemented",
                verification=dict(route="cloud",reason="Run tests"))))
        def ci(repo,branch,sha,**kw):
            return dict(status="passed",commit_sha=sha,run_count=1,run_ids=[1],
                        observed_at="2026-12-09T12:00:00+00:00")
        parent={"a"*40:"0"*40,"c"*40:"a"*40,"d"*40:"c"*40}
        with patch.object(self.workers,"_send_locked") as send, \
             patch("github_work.verify_remote_branch",return_value=True), \
             patch("feedback_loop.read_commit_identity",side_effect=lambda repo,sha,**kw:
                 dict(sha=sha,tree=sha,parents=[parent[sha]])), \
             patch("github_ci.observe_ci",side_effect=ci):
            send.side_effect=[SimpleNamespace(text='{"action":"delegate","instruction":"Part one"}'),
                response_for("c"*40),SimpleNamespace(text='{"action":"delegate","instruction":"Part two"}'),
                response_for("d"*40),SimpleNamespace(text='{"action":"finish","message":"Review complete"}')]
            self.assertEqual(self.workers.continue_recovered_activity(self.host,0),"c"*40)
            self.host.work=WorkState(str(self.root/"work.json"))
            self.assertEqual(self.workers.continue_recovered_activity(self.host,0),"d"*40)
            self.assertEqual(self.workers.continue_recovered_activity(self.host,0),"finish")
            self.assertIsNone(self.workers.continue_recovered_activity(self.host,0))
        self.assertEqual([call.args[0] for call in send.call_args_list],
            ["coordinator","developer","coordinator","developer","coordinator"])
        self.assertIn("c"*40,send.call_args_list[3].args[1])
        self.assertEqual(self.host.work.feedback_snapshot(wid)["status"],"needs_review")
        self.assertEqual(self.host.work.feedback_snapshot(wid)["result"]["commit_sha"],"d"*40)

    def test_parallel_native_developers_use_distinct_chats_and_branches(self):
        import json
        from threading import Barrier
        from test_feedback_loop import ci_for, identity_for, route as verification_route
        from github_work import parse_coordinator
        self.registry.remember("developer-01","parallel-one")
        self.registry.remember("developer-02","parallel-two")
        extra={lane:object.__new__(BrowserlessHTTPClient)
               for lane in ("developer-01","developer-02")}
        self.workers=TrustedNativeWorkers(self.coordinator,self.developer,self.registry,
            {"native":"owner/native"},frozenset({10}),factory_enabled=True,parallel_clients=extra)
        self.host._gateway_runtime.native_workers=self.workers
        admission=self.admit()
        wid=self.reserve()
        worker=self.background(admission,wid)
        barrier=Barrier(2,timeout=5)
        branch_by_lane={}
        shas={"developer-01":"b"*40,"developer-02":"c"*40}
        base="a"*40
        def fake(client,prompt,**kw):
            lane=next(k for k,v in extra.items() if v is client)
            cid=self.registry.get(lane)
            self.assertEqual(kw["conversation"],cid)
            kw["on_dispatch_identity"](dict(conversation_id=cid,
                parent_message_id="parent",user_message_id="user",temporary=False))
            import re
            branch=re.search(r"create EXACTLY this isolated work branch: ([^ .]+)",prompt).group(1)
            branch_by_lane[lane]=branch
            self.assertIn(base,prompt)
            barrier.wait()
            self.assertTrue(all(row["state"]=="generating" for row in
                self.workers.chat_states({"native":"owner/native"})
                if row["lane"].startswith("developer-")))
            barrier.wait()
            return SimpleNamespace(text=json.dumps(dict(status="ready",repository="owner/native",
                branch=branch,commit_sha=shas[lane],summary="Implemented",verification=verification_route())),
                submitted_user_message_id="user",request=SimpleNamespace(conversation_id=cid,
                    parent_message_id="parent",requested_model="gpt-6-2-thinking",
                    sent_model="gpt-6-2-thinking",observed_model="gpt-6-2-thinking",
                    requested_reasoning_effort="high",sent_reasoning_effort="extended",
                    observed_reasoning_effort="extended",temporary=False,is_continuation=True,
                    has_media=False,handoff_recovery_mode=None),
                conversation=SimpleNamespace(conversation_id=cid,message_id="assistant",finish_reason="stop"))
        with patch.object(BrowserlessHTTPClient,"send",fake), \
             patch("github_work.remote_branch_absent",return_value=True), \
             patch("github_work.verify_remote_branch",return_value=True), \
             patch("feedback_loop.read_commit_identity",side_effect=lambda repo,sha,**kw:identity_for(sha,base)), \
             patch("github_ci.observe_ci",side_effect=lambda repo,branch,sha,**kw:ci_for(sha,"passed")):
            results=worker.parallel_work(work_id=wid,repo="owner/native",branch=self.branch,base_sha=base,
                authorized_task="implement feature",human_request=self.request,
                instructions=["Part A","Part B"],workdir=self.root,ci_wait=0,permitted=lambda:True)
        self.assertEqual(len(set(branch_by_lane.values())),2)
        self.assertEqual([r["status"] for r in results],["verified","verified"])
        self.assertEqual({r["commit_sha"] for r in results},set(shas.values()))
        self.assertEqual(self.registry.registered(),ChatRegistry(str(self.root/"chats.json")).registered())
        self.assertEqual(parse_coordinator('{"action":"delegate_parallel","instructions":["A","B"]}',
            first=False,continuous=True,parallel_slots=2),("delegate_parallel",["A","B"]))
        with self.assertRaises(ValueError):
            parse_coordinator('{"action":"delegate_parallel","instructions":["A","B"]}',
                first=False,continuous=True,parallel_slots=1)

    def test_coordinator_can_send_and_receive_factory_notes_in_normal_turn(self):
        import json
        from collaboration_state import CollaborationStore
        from collaboration_protocol import message
        self.workers.factory_enabled=True
        self.host.control=self.control
        self.host.collaboration=CollaborationStore(self.root/"peer.sqlite3","ragna",
            ["wolf"],["owner/native"])
        store=self.host.collaboration
        store.receive(message("wolf","ragna","owner/native","I am implementing B.",factory=True))
        admission=self.admit()
        wid=self.reserve()
        worker=self.background(admission,wid)
        with self.fake_send():
            send=BrowserlessHTTPClient.send
            def fake(client,prompt,**kw):
                result=send(client,prompt,**kw)
                self.assertIn("I am implementing B.",prompt)
                result.text=json.dumps(dict(action="delegate",instruction="Implement A",
                    peer_messages=[dict(peer="wolf",text="I will implement A.",thread=None)]))
                return result
            with patch.object(BrowserlessHTTPClient,"send",fake):
                result=worker.next_step(work_id=wid,project="native",repo="owner/native",
                    task="implement feature",report="verified",permitted=lambda:True)
        self.assertEqual(result,("delegate","Implement A"))
        self.assertEqual(len(self.calls),1)
        self.assertEqual(store.pending()[0]["payload"]["text"],"I will implement A.")
        self.assertEqual(store.pending()[0]["type"],"factory.message")
        self.assertEqual(store.recent(),[])

    def test_wait_peer_only_resumes_for_new_incoming_same_repository_note(self):
        import json
        from collaboration_state import CollaborationStore
        from collaboration_protocol import message
        self.workers.factory_enabled=True
        self.host.control=self.control
        self.host.collaboration=CollaborationStore(self.root/"wait.sqlite3","ragna",
            ["wolf"],["owner/native","owner/other"])
        store=self.host.collaboration
        old=message("wolf","ragna","owner/native","Old note",factory=True)
        store.receive(old)
        worker=self.background(self.admit(),self.reserve())
        waiting=Mock(return_value=True)
        replies=[dict(action="wait_peer",message="Waiting for B"),
                 dict(action="delegate",instruction="Integrate B")]
        def poll(seconds):
            self.assertEqual(len(self.calls),1)
            self.assertEqual(self.workers.chat_states({"native":"owner/native"})[0]["state"],"waiting_peer")
            if pause.call_count==1:
                store.receive(old)  # duplicate
                store.say("wolf","owner/native","Outgoing note",factory=True)
                store.receive(message("wolf","ragna","owner/other","Wrong repo",factory=True))
            else:
                store.receive(message("wolf","ragna","owner/native","B ready at verified branch",factory=True))
        with self.fake_send():
            send=BrowserlessHTTPClient.send
            def fake(client,prompt,**kw):
                result=send(client,prompt,**kw)
                if len(self.calls)==2:
                    self.assertIn("B ready at verified branch",prompt)
                result.text=json.dumps(replies.pop(0))
                return result
            with patch.object(BrowserlessHTTPClient,"send",fake), \
                 patch("github_work.sleep",side_effect=poll) as pause:
                decision=worker.next_step(work_id=1,project="native",repo="owner/native",
                    task="implement feature",report="verified base",permitted=lambda:True,on_wait=waiting)
        self.assertEqual(decision,("delegate","Integrate B"))
        self.assertEqual(pause.call_count,2)
        self.assertEqual([c[2]["conversation"] for c in self.calls],["old-controller"]*2)
        self.assertEqual([c.args for c in waiting.call_args_list],[(True,"Waiting for B"),(False,"Waiting for B")])
        self.assertTrue(self.work.active(1))

    def test_wait_peer_stops_without_another_model_turn(self):
        from collaboration_state import CollaborationStore
        self.workers.factory_enabled=True
        self.host.control=self.control
        self.host.collaboration=CollaborationStore(self.root/"stop-wait.sqlite3","ragna",
            ["wolf"],["owner/native"])
        worker=self.background(self.admit(),self.reserve())
        with self.fake_send():
            send=BrowserlessHTTPClient.send
            def fake(client,prompt,**kw):
                result=send(client,prompt,**kw)
                result.text='{"action":"wait_peer","message":"Waiting for peer"}'
                return result
            with patch.object(BrowserlessHTTPClient,"send",fake), \
                 patch("github_work.sleep",side_effect=lambda _:self.control.stop()) as pause:
                decision=worker.next_step(work_id=1,project="native",repo="owner/native",
                    task="implement feature",report="verified",permitted=lambda:self.control.permits(self.source.generation),
                    on_wait=lambda *args:True)
        self.assertIsNone(decision)
        self.assertEqual(pause.call_count,1)
        self.assertEqual(len(self.calls),1)

    def test_wait_peer_reply_arriving_during_coordinator_turn_is_not_lost(self):
        from collaboration_state import CollaborationStore
        from collaboration_protocol import message
        self.workers.factory_enabled=True
        self.host.control=self.control
        self.host.collaboration=CollaborationStore(self.root/"race-wait.sqlite3","ragna",
            ["wolf"],["owner/native"])
        store=self.host.collaboration
        worker=self.background(self.admit(),self.reserve())
        with self.fake_send():
            send=BrowserlessHTTPClient.send
            def fake(client,prompt,**kw):
                result=send(client,prompt,**kw)
                if len(self.calls)==1:
                    store.receive(message("wolf","ragna","owner/native","Already answered",factory=True))
                    result.text='{"action":"wait_peer","message":"Waiting for peer"}'
                else:
                    self.assertIn("Already answered",prompt)
                    result.text='{"action":"finish","message":"Goal achieved"}'
                return result
            with patch.object(BrowserlessHTTPClient,"send",fake),patch("github_work.sleep") as pause:
                decision=worker.next_step(work_id=1,project="native",repo="owner/native",
                    task="implement feature",report="verified",permitted=lambda:True,on_wait=lambda *args:True)
        pause.assert_not_called()
        self.assertEqual(decision,("finish","Goal achieved"))
        self.assertEqual(len(self.calls),2)

    def test_factory_creates_missing_work_chats_on_first_use_and_reuses_them(self):
        registry=ChatRegistry(str(self.root/"fresh.json"),main_id="main")
        extra=object.__new__(BrowserlessHTTPClient)
        self.workers=TrustedNativeWorkers(self.coordinator,self.developer,registry,
            {"native":"owner/native"},frozenset({10}),factory_enabled=True,
            parallel_clients={"developer-01":extra})
        self.host._gateway_runtime.native_workers=self.workers
        self.assertEqual(registry.registered(),{})
        worker=self.background(self.admit(),self.reserve())
        clients={self.coordinator:"new-coordinator",self.developer:"new-developer",extra:"new-extra"}
        calls=[]
        def fake(client,prompt,**kw):
            cid=kw["conversation"]
            returned=clients[client]
            calls.append(cid)
            kw["on_dispatch_identity"](dict(conversation_id=cid,
                parent_message_id="parent",user_message_id="user",temporary=False))
            return SimpleNamespace(text="synthetic",submitted_user_message_id="user",
                request=SimpleNamespace(conversation_id=returned,parent_message_id="parent",
                    requested_model="gpt-6-2-thinking",sent_model="gpt-6-2-thinking",
                    observed_model="gpt-6-2-thinking",requested_reasoning_effort="high",
                    sent_reasoning_effort="extended",observed_reasoning_effort="extended",
                    temporary=False,is_continuation=cid is not None,has_media=False,
                    handoff_recovery_mode=None),
                conversation=SimpleNamespace(conversation_id=returned,message_id="assistant",finish_reason="stop"))
        with patch.object(BrowserlessHTTPClient,"send",fake):
            for lane,client in (("coordinator",self.coordinator),("developer",self.developer),("developer-01",extra)):
                self.assertEqual(worker._turn(lane,client,"first task",work_id=1),"synthetic")
                self.assertEqual(worker._turn(lane,client,"next task",work_id=1),"synthetic")
        self.assertEqual(calls,[None,"new-coordinator",None,"new-developer",None,"new-extra"])
        self.assertEqual(ChatRegistry(str(self.root/"fresh.json"),main_id="main").registered(),
            {"coordinator":"new-coordinator","developer":"new-developer","developer-01":"new-extra"})

    def test_missing_persistent_chat_and_overlapping_runtime_rejected(self):
        empty=ChatRegistry(str(self.root/"empty.json"),main_id="main")
        with self.assertRaises(ValueError):
            TrustedNativeWorkers(self.coordinator,self.developer,empty,
                {"native":"owner/native"},frozenset({10}))
        bridge=Mock()
        loop=Mock(bridge=bridge)
        propose=object.__new__(GatewayCwaTransport)
        propose._client=object.__new__(BrowserlessHTTPClient)
        with self.assertRaises(ValueError):
            GatewayRuntime(bridge,loop,Mock(),propose,{"other":("owner/native",55)},
                native_workers=self.workers)
        propose._client=self.coordinator
        with self.assertRaises(ValueError):
            GatewayRuntime(bridge,loop,Mock(),propose,{"protected":("owner/protected",55)},
                native_workers=self.workers)

    def test_explicit_configuration_and_scope_required(self):
        cfg=SimpleNamespace(**vars(self.config),agent_profile="ragna",work_enabled=True,
            mission_execution_enabled=True,mission_cognition_enabled=True,action_mode="execute",
            work_ci_verify=True,auth_file="auth.json",model="gpt-6-2-thinking",effort="high")
        env=dict(GATEWAY_MODE="experimental",GATEWAY_EXPERIMENTAL_ACK="on",
            GATEWAY_SOURCE_EGRESS_ACK="on",GATEWAY_PROJECTS="protected=55",
            GATEWAY_MODEL_PROVIDER="cwa",GATEWAY_GITHUB_TOKEN_FILE="token",
            GATEWAY_TRUSTED_NATIVE_ACK="on",GATEWAY_TRUSTED_NATIVE_PROJECTS="native")
        self.assertTrue(callable(factory_from_env(env,cfg)))
        with self.assertRaises(ValueError):
            factory_from_env({**env,"GATEWAY_TRUSTED_NATIVE_ACK":"factory"},cfg)
        cfg.conversation_id="main"
        self.assertTrue(callable(factory_from_env({**env,"GATEWAY_TRUSTED_NATIVE_ACK":"factory",
            "GATEWAY_TRUSTED_PERSONALITY_ACK":"on"},cfg)))
        for key,value in (("GATEWAY_TRUSTED_NATIVE_ACK","off"),
            ("GATEWAY_TRUSTED_NATIVE_PROJECTS","protected"),("GATEWAY_TRUSTED_NATIVE_PROJECTS","other"),
            ("GATEWAY_MODEL_PROVIDER","groq"),("GATEWAY_MODE","off")):
            with self.assertRaises(ValueError):
                factory_from_env({**env,key:value},cfg)
