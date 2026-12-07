"""PA-03a: real local journal and controlled Personality reply; no remote effects."""
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from agent_control import ControlState
from agent_relay import AgentRelay
from gateway_personality import TrustedPersonality, BrowserlessHTTPClient
from gateway_cognition import GatewayCognition
from gateway_cwa import GatewayCwaTransport
from gateway_runtime import GatewayRuntime
from project_natural_control import NaturalControl
import test_project_gateway_admission as fixture


class NaturalTests(TestCase):
    def setUp(self):
        self.a=fixture.RemoteAgencyTests()
        self.addCleanup(self.a.doCleanups)
        self.a.setUp()
        self.f=self.a.f
        self.gid=self.f.a.start_standing(self.f.oid,self.a.sha,owner=10,
            policy=self.f.p,message_id=13)
        self.lane=NaturalControl(self.f.a,self.f.g)
        self.n=100

    def message(self,text,mid):
        return dict(chat=dict(id=-123,type="supergroup"),message_id=mid,
            **{"from":dict(id=10,is_bot=False)},text=text)

    def claim(self,text="Рагна, добавь документацию к функции в Demo"):
        self.n+=1
        msg=self.message(text,self.n)
        self.assertTrue(self.lane.record(msg,self.n,self.f.p))
        self.assertFalse(self.lane.record(msg,self.n,self.f.p))
        c=self.lane.claim(self.n,msg,self.f.p)
        self.assertIsNotNone(c)
        self.assertIsNone(self.lane.claim(self.n,msg,self.f.p))
        self.assertTrue(self.lane.ack(c,dict(conversation_id="main",parent_message_id="parent",
            user_message_id="user-"+str(self.n),temporary=False),self.f.p))
        return c

    def decision(self,c,action="assign"):
        task=dict(title="Doc",description="Document function without changing code",
                  criteria=["Docstring added","Pinned CI passes"],priority=60,gateway_paths=["a.py"])
        return json.dumps(dict(claim_sha256=c["claim_sha256"],action=action,
            target=None if action in ("talk","clarify") else self.gid,
            task=task if action=="assign" else None,reply="Обсудим."))

    def finish(self,c,action="assign"):
        return self.lane.finish(c,self.decision(c,action),self.f.p)

    def test_discussion_no_graph_or_debit_and_no_replay(self):
        c=self.claim("Рагна, что думаешь о проекте Demo?")
        self.assertEqual(self.finish(c,"talk"),"Обсудим.")
        self.assertEqual(self.f.g.snapshot(self.f.oid,owner=10,policy=self.f.p)["revision"],2)
        self.assertEqual(self.f.used(),0)
        with self.assertRaises(ValueError):
            self.finish(c,"talk")

    def test_assignment_atomic_source_and_existing_runtime(self):
        c=self.claim()
        self.assertIn("исполнение пока не подтверждено",self.finish(c))
        with self.f.k.transaction() as db:
            rev,tasks=self.f.g._load(db,self.f.oid)
            self.assertEqual(rev,3)
            t=tasks["natural-"+format(self.n,"x")]
            self.assertEqual(t["gateway_paths"],["a.py"])
            self.assertEqual(db.execute("SELECT kind FROM project_changes WHERE message_id=?",(self.n,)).fetchone(),
                             ("natural_task_added",))
            self.assertEqual(db.execute("SELECT state FROM project_natural_messages").fetchone(),("applied",))
        self.assertEqual(self.f.used(),0)
        out=self.a.tick()
        self.assertEqual(out["grant_id"],self.gid)
        m=self.f.m.latest(self.f.p)
        self.assertEqual(m["agency_origin"]["task_key"],"natural-"+format(self.n,"x"))
        self.assertEqual(m["cognition"]["state"],"observed")
        self.assertEqual(m["cognition"]["decision"]["task"],t["description"])
        self.assertIn("no planning model call",m["cognition"]["decision"]["reason"])
        self.assertEqual(m["criteria"],t["criteria"])
        self.assertEqual(m["used_decisions"],1)
        self.assertEqual(m["used_worker_turns"],0)
        self.assertIsNone(self.f.m.claim_cognition(self.f.p))
        from mission_admission import AdmissionFacts
        dispatch=self.f.m.reserve_dispatch(self.f.p,AdmissionFacts(True,False,{"status":"idle","id":0}))
        self.assertIsNotNone(dispatch)
        self.assertEqual(dispatch["mission_id"],m["mission_id"])
        self.assertFalse(dispatch["merge_allowed"])

    def test_pause_assign_resume_then_revoke(self):
        self.finish(self.claim("Рагна, приостанови Demo"),"pause")
        self.assertIsNone(self.a.tick())
        self.assertIn("приостановлен",self.finish(self.claim()))
        self.assertIsNone(self.a.tick())
        self.finish(self.claim("Рагна, продолжай Demo"),"resume")
        self.assertIsNotNone(self.a.tick())
        self.finish(self.claim("Рагна, отзови разрешение Demo"),"revoke")
        self.assertEqual(self.f.m.latest(self.f.p)["end_reason"],"agency_parent_revoked")
        self.assertIsNone(self.a.tick())
        with self.assertRaises(ValueError):
            self.finish(self.claim())

    def test_scope_stale_revision_and_forged_hash_fail_closed(self):
        c=self.claim()
        d=json.loads(self.decision(c))
        d["task"]["gateway_paths"]=["other.py"]
        with self.assertRaises(ValueError):
            self.lane.finish(c,json.dumps(d),self.f.p)
        d=json.loads(self.decision(c))
        d["claim_sha256"]="f"*64
        with self.assertRaises(ValueError):
            self.lane.finish(c,json.dumps(d),self.f.p)
        self.f.set_paths(["a.py"],msg=25,rev=2,description="Changed")
        with self.assertRaises(ValueError):
            self.finish(c)
        self.assertEqual(self.f.used(),0)

    def test_restart_acknowledged_not_replayed_and_generation(self):
        c=self.claim()
        with self.assertRaises(ValueError):
            self.lane.finish(c,self.decision(c),replace(self.f.p,generation=1))
        self.lane=NaturalControl(self.f.a,self.f.g)
        with self.assertRaises(ValueError):
            self.finish(c)
        with self.f.k.transaction() as db:
            self.assertEqual(db.execute("SELECT state FROM project_natural_messages").fetchone(),("interrupted",))
        self.assertEqual(self.f.used(),0)

    def test_status_is_host_facts_not_model_claim(self):
        c=self.claim("Рагна, как продвигается Demo?")
        d=json.loads(self.decision(c,"status"))
        d["reply"]="All tasks completed!"
        result=self.lane.finish(c,json.dumps(d),self.f.p)
        self.assertIn("Принято: 0",result)
        self.assertNotIn("All tasks completed",result)

    def test_atomic_failure_does_not_leave_task_or_receipt(self):
        c=self.claim()
        with patch("project_natural_control.task_contract",side_effect=ValueError("fixture")):
            with self.assertRaises(ValueError):
                self.finish(c)
        self.assertEqual(self.f.g.snapshot(self.f.oid,owner=10,policy=self.f.p)["revision"],2)
        with self.f.k.transaction() as db:
            self.assertEqual(db.execute("SELECT state FROM project_natural_messages").fetchone(),("acknowledged",))
            self.assertIsNone(db.execute("SELECT 1 FROM project_changes WHERE message_id=?",(self.n,)).fetchone())

    def test_untrusted_source_and_conflicting_replay(self):
        msg=self.message("Рагна, работай",99)
        for change in ({"forward_origin":{}},{"reply_to_message":{}},{"from":{"id":10,"is_bot":True}},
                       {"from":{"id":999,"is_bot":False}}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                self.lane.record({**msg,**change},99,self.f.p)
        self.assertTrue(self.lane.record(msg,99,self.f.p))
        with self.assertRaises(ValueError):
            self.lane.record({**msg,"text":"different"},99,self.f.p)

    def test_ambiguous_objective_no_effect(self):
        other=self.f.k.objective(self.f.pid,"Second direction",["Pass"],
            owner=10,policy=self.f.p,message_id=30)
        self.f.a.start_standing(other,self.a.sha,owner=10,policy=self.f.p,message_id=31)
        c=self.claim("Рагна, добавь документацию в Demo")
        with self.assertRaisesRegex(ValueError,"natural_ambiguous_target"):
            self.finish(c)
        self.assertEqual(self.f.used(),0)

    def host(self):
        control=ControlState(str(self.f.j.path.parent/"natural-control.json"))
        client=object.__new__(BrowserlessHTTPClient)
        personality=TrustedPersonality(client,conversation_id="main",owners=frozenset({10}),
            chat_id=-123,permitted=control.permits)
        transport=object.__new__(GatewayCwaTransport)
        transport._client=object()
        runtime=object.__new__(GatewayRuntime)
        runtime.personality=personality
        runtime.propose=transport
        h=SimpleNamespace(project_natural_control=self.lane,control=control,
            _gateway_runtime=runtime,_gateway_cognition=GatewayCognition(transport),
            _run_permitted=control.permits,_mission_policy=lambda gen:replace(self.f.p,generation=gen),
            bot_username="ragnacobot",bot_id=5,agent_name="Ragna",last_send_time=0,
            config=SimpleNamespace(conversation_id="main",chat_id=-123,min_interval_seconds=0,
                peers=frozenset(),allowed_user_ids=frozenset({10}),peer_bot_ids=frozenset(),
                bot_aliases=("рагна",)),api=Mock(),group_context=Mock(),
            _fence_intent_storage_failure=Mock())
        h._natural_project_reply=lambda *a,**kw:AgentRelay._natural_project_reply(h,*a,**kw)
        return h

    def model(self,h,stop=False,action="assign"):
        def fake(client,prompt,**kw):
            self.assertIs(client,h._gateway_runtime.personality._client)
            self.assertEqual(kw["conversation"],"main")
            self.assertEqual(kw["reasoning_effort"],"high")
            self.assertFalse(kw["temporary"])
            c=json.loads(prompt.split("Claim JSON:\n",1)[1])
            kw["on_dispatch_identity"](dict(conversation_id="main",parent_message_id="parent",
                user_message_id="user",temporary=False))
            if stop:
                h.control.stop()
            return SimpleNamespace(text=self.decision(c,action),submitted_user_message_id="user",
                conversation=SimpleNamespace(conversation_id="main",message_id="assistant",finish_reason="stop"),
                request=SimpleNamespace(conversation_id="main",parent_message_id="parent",
                    temporary=False,is_continuation=True,requested_model="gpt-6-2-thinking",
                    sent_model="gpt-6-2-thinking",observed_model="gpt-6-2-thinking",
                    requested_reasoning_effort="high",sent_reasoning_effort="extended",
                    observed_reasoning_effort="extended",has_media=False,handoff_recovery_mode=None))
        # Autospec preserves instance-method binding: fake receives the actual client.
        return patch.object(BrowserlessHTTPClient,"send",autospec=True,side_effect=fake)

    def test_host_real_personality_ack_and_public_result(self):
        h=self.host()
        msg=self.message("@ragnacobot добавь документацию в Demo",101)
        self.assertTrue(AgentRelay._capture_natural_project(h,dict(update_id=101,message=msg)))
        with self.model(h) as model:
            AgentRelay._gateway_main_reply(h,msg,0,update_id=101)
            AgentRelay._gateway_main_reply(h,msg,0,update_id=101)
            self.assertEqual(model.call_count,1)
        self.assertEqual(h.api.call.call_count,1)
        public=h.api.call.call_args.args[1]["text"]
        self.assertIn("Добавила задачу",public)
        self.assertNotIn("claim_sha256",public)
        with self.f.k.transaction() as db:
            state,ack=db.execute("SELECT state,ack FROM project_natural_messages WHERE update_id=101").fetchone()
            self.assertEqual(state,"applied")
            self.assertEqual(json.loads(ack)["user_message_id"],"user")
        self.assertEqual(self.f.used(),0)
        self.assertIsNotNone(self.a.tick())

    def test_host_global_stop_during_model_prevents_effect(self):
        h=self.host()
        msg=self.message("@ragnacobot добавь документацию в Demo",101)
        self.assertTrue(AgentRelay._capture_natural_project(h,dict(update_id=101,message=msg)))
        with self.model(h,stop=True) as model:
            AgentRelay._gateway_main_reply(h,msg,0,update_id=101)
            self.assertEqual(model.call_count,1)
        # Prove the stop actually occurred after the durable dispatch ACK.
        self.assertTrue(h.control.paused)
        self.assertEqual(h.control.generation(),1)
        with self.f.k.transaction() as db:
            state,ack=db.execute("SELECT state,ack FROM project_natural_messages WHERE update_id=101").fetchone()
            self.assertEqual(state,"denied")
            self.assertEqual(json.loads(ack)["user_message_id"],"user")
            self.assertIsNone(db.execute("SELECT 1 FROM project_changes WHERE message_id=101").fetchone())
        h.api.call.assert_not_called()
        self.assertEqual(self.f.g.snapshot(self.f.oid,owner=10,policy=self.f.p)["revision"],2)
        self.assertEqual(self.f.used(),0)
