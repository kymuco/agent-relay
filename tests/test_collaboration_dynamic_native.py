"""Dynamic bridge uses real MissionStore and controlled GitHub observations."""
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from agent_events import EventJournal
from agent_relay import AgentRelay
from mission_state import MissionStore,MissionRequest,MissionRejected
from collaboration_dynamic_native import DynamicNative,tick
from collaboration_protocol import decode,encode,ProtocolError
import test_collaboration_commitment_github as fixture
from test_collaboration_natural import REPO


class Host:
    _mission_policy=AgentRelay._mission_policy
    _colab_work_policy=AgentRelay._colab_work_policy

    def __init__(self,test,bridge):
        self.test=test
        self.dynamic_native=bridge
        self.control=test.control
        self.config=SimpleNamespace(mission_allowed_user_ids=frozenset({42}),chat_id=-123,
            action_auto_projects={"demo"},mission_execution_enabled=True,
            collaboration_shared_work=False,collaboration_cognition_enabled=True,
            collaboration_shared_integration=False,collaboration_shared_revision=False,
            mission_self_correction=False,action_mode="execute",mission_cognition_enabled=True,
            work_executor="github")
        self.work_repos={"demo":REPO}
        self.work_projects={"demo":object()}
        self.work=object()
        self.mission_cognition=object()
        self.journal=EventJournal(test.root/"native.db","bot-42")
        self.missions=MissionStore(self.journal,clock=lambda:test.now)

    def _test_evidence_projects(self):
        return {"demo"}


class NativeBridgeTests(unittest.TestCase):
    setUp=fixture.GitHubNegotiationTests.setUp
    node=fixture.GitHubNegotiationTests.node
    tick=fixture.GitHubNegotiationTests.tick
    accept=fixture.GitHubNegotiationTests.accept
    view=fixture.GitHubNegotiationTests.view

    def setup_bridge(self):
        self.bridge=DynamicNative(self.a)
        self.host=Host(self,self.bridge)

    def offer_dev(self,data):
        return dict(action="offer",number=2,text="Could you implement the boundary check?",
            offer=dict(performer="ragna",mode="development",goal="Implement boundary check",
                       criteria=["Handle boundary input"],paths=["a.py"],dependencies=[],
                       deadline=1900,supersedes=None))

    def accepted(self):
        self.assertTrue(self.tick(self.b,self.offer_dev))
        self.assertTrue(self.tick(self.b))
        self.assertTrue(self.tick(self.a,self.accept))
        self.assertTrue(self.tick(self.a))
        self.assertEqual(self.view(self.a)["commitments"][0]["state"],"accepted")

    def enable(self):
        return self.bridge.enable(self.m["id"],1,owner=42,generation=self.gen)

    def step(self):
        tick(self.host,self.bridge,self.gen)

    def latest(self):
        return self.host.missions.latest(self.host._mission_policy(self.gen))

    def rows(self):
        with closing(self.bridge.store.connect()) as db:
            return db.execute("SELECT state,mission_id,result FROM dynamic_launches").fetchall()

    def test_b01_real_native_grant_requires_explicit_authority_and_receipt(self):
        self.setup_bridge()
        self.accepted()
        self.step()
        self.assertIsNone(self.latest())
        self.assertTrue(self.enable())
        self.step()
        m=self.latest()
        self.assertEqual(m["status"],"active")
        self.assertEqual(m["shared_origin"]["dynamic"]["owner"],42)
        self.assertEqual(m["shared_origin"]["paths"],["a.py"])
        self.assertEqual((m["max_decisions"],m["max_tasks"],m["max_worker_turns"]),(12,1,1))
        self.assertLessEqual(m["expires_at"],1900-120)
        self.assertFalse(m["merge_allowed"])
        self.assertEqual(self.rows(),[("launched",m["mission_id"],None)])
        self.step()
        self.assertEqual(self.latest()["mission_id"],m["mission_id"])
        self.assertFalse(self.enable())
        with self.assertRaisesRegex(ProtocolError,"dynamic_work_grant_conflict"):
            self.bridge.enable(self.m["id"],2,owner=42,generation=self.gen)

    def gateway_profile(self,*,repository_id=99,ci=True):
        from gateway_runtime import GatewayRuntime
        from gateway_model import ProposalTransport
        from gateway_cognition import GatewayCognition
        from types import MappingProxyType
        host=self.host
        # Same type checks and configuration as the production startup.
        # No provider or GitHub calls are made by the admission test.
        transport=ProposalTransport("openai","fixture","x"*32)
        bridge=SimpleNamespace(store=host.missions)
        runtime=GatewayRuntime(bridge,SimpleNamespace(bridge=bridge),object(),
                               transport,{"demo":(REPO,repository_id)})
        host._gateway_cwa_blocked=True
        host._gateway_runtime=runtime
        host._gateway_required_projects=MappingProxyType(dict(runtime.projects))
        host._gateway_cognition=GatewayCognition(transport)
        host.mission_cognition=SimpleNamespace(stateless=host._gateway_cognition.mission_text)
        host.config.work_ci_verify=ci
        host._test_evidence_projects=lambda: AgentRelay._test_evidence_projects(host)

    def test_sec02f4_gateway_admits_real_accepted_commitment_without_local_tests(self):
        self.setup_bridge()
        self.gateway_profile()
        self.accepted()
        self.assertEqual(self.host._test_evidence_projects(),frozenset())
        self.step()
        self.assertIsNone(self.latest())
        self.assertEqual(self.rows(),[])
        self.enable()
        self.step()
        m=self.latest()
        self.assertIsNotNone(m)
        self.assertEqual(m["status"],"active")
        self.assertEqual(m["shared_origin"]["paths"],["a.py"])
        self.assertEqual((m["max_decisions"],m["max_tasks"],m["max_worker_turns"]),(12,1,1))
        self.assertFalse(m["merge_allowed"])
        self.assertEqual(self.rows(),[("launched",m["mission_id"],None)])
        self.step()
        self.assertEqual(self.latest()["mission_id"],m["mission_id"])
        self.assertEqual(self.host._test_evidence_projects(),frozenset())

    def test_sec02f4_gateway_never_uses_legacy_admission_without_origin(self):
        self.setup_bridge()
        self.gateway_profile()
        req=MissionRequest("demo",2,12,1,1,"Implement boundary check",("Handle boundary input",))
        with self.assertRaisesRegex(ProtocolError,"gateway_native_origin_denied"):
            self.host._colab_work_policy(req,REPO+"#2",self.gen)

    def test_sec02f4_gateway_admission_denials_are_durable_and_one_shot(self):
        for case,reason in (
                ("ci","gateway_native_ci_required"),
                ("identity","gateway_native_repository_denied"),
                ("route","gateway_native_route_unavailable"),
                ("cognition","gateway_native_route_unavailable"),
                ("fence","gateway_native_repository_denied")):
            with self.subTest(case=case):
                # Fresh independent fixture per denial; no external effects.
                f=NativeBridgeTests()
                self.addCleanup(f.doCleanups)
                f.setUp()
                f.setup_bridge()
                f.gateway_profile(repository_id=100 if case=="identity" else 99,ci=case!="ci")
                f.accepted()
                f.enable()
                if case=="route":
                    f.host._gateway_runtime=None
                if case=="cognition":
                    f.host.mission_cognition.stateless=None
                if case=="fence":
                    f.host._gateway_required_projects={}
                f.step()
                self.assertIsNone(f.latest())
                self.assertEqual(f.rows(),[("blocked",None,None)])
                self.assertIn("reason "+reason,f.bridge.status(42))
                f.bridge=DynamicNative(f.a)
                f.host.dynamic_native=f.bridge
                f.step()
                self.assertIsNone(f.latest())
                self.assertEqual(f.rows(),[("blocked",None,None)])
                self.assertIn("reason "+reason,f.bridge.status(42))

    def test_sec01b3_native_contract_rejects_changed_launch_ceiling(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        with closing(self.bridge.store.connect()) as db,db:
            raw=db.execute("SELECT authority FROM dynamic_work_grants WHERE objective_id=?",
                (self.m["id"],)).fetchone()[0]
            self.assertEqual(decode(raw)["max_launches"],1)
            db.execute("UPDATE dynamic_work_grants SET launch_limit=2 WHERE objective_id=?",
                (self.m["id"],))
        self.assertIsNone(self.bridge.claim(self.gen,self.owners))
        self.assertEqual(self.rows(),[])

    def test_sec01b3_native_contract_rechecked_after_launch(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        self.step()
        self.assertEqual(self.latest()["status"],"active")
        with closing(self.bridge.store.connect()) as db,db:
            db.execute("UPDATE dynamic_work_grants SET authority=? WHERE objective_id=?",
                (encode(dict(schema="unknown")),self.m["id"]))
        self.assertEqual(self.bridge.live_origins(self.gen,self.owners),frozenset())
        self.assertEqual(self.latest()["status"],"invalidated")

    def test_sec01b3_legacy_native_grant_retains_existing_limit(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        with closing(self.bridge.store.connect()) as db,db:
            db.execute("UPDATE dynamic_work_grants SET authority=NULL WHERE objective_id=?",
                (self.m["id"],))
        self.step()
        self.assertEqual(self.latest()["status"],"active")
        self.assertEqual(len(self.rows()),1)
        self.assertIsNone(self.bridge.claim(self.gen,self.owners))

    def test_b02_lost_cross_database_ack_reconciles_exact_origin(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        with patch.object(self.bridge,"launched",side_effect=OSError("lost local ack")):
            with self.assertRaises(OSError):
                self.step()
        mid=self.latest()["mission_id"]
        self.assertEqual(self.rows(),[("claimed",None,None)])
        self.bridge=DynamicNative(self.a)
        self.host.dynamic_native=self.bridge
        self.host.missions=MissionStore(self.host.journal,clock=lambda:self.now)
        self.step()
        self.assertEqual(self.rows(),[("launched",mid,None)])
        self.assertEqual(self.latest()["mission_id"],mid)

    def test_b03_reservation_without_native_record_never_replays(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        claim=self.bridge.claim(self.gen,self.owners)
        self.assertIsNotNone(claim)
        self.bridge=DynamicNative(self.a)
        self.host.dynamic_native=self.bridge
        self.step()
        self.assertIsNone(self.latest())
        state,mid,raw=self.rows()[0]
        self.assertEqual((state,mid),("observed",None))
        self.assertEqual(decode(raw)["status"],"not_started")
        self.assertIsNone(self.bridge.claim(self.gen,self.owners))
        self.step()
        self.assertEqual(self.rows(),[(state,mid,raw)])
        self.assertIsNone(self.latest())

    def test_b04_close_invalidates_native_authority_and_preserves_observation(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        self.step()
        m=self.latest()
        self.assertTrue(self.a.close(self.m["id"],42))
        self.assertEqual(self.host._mission_policy(self.gen).dynamic_origins,frozenset())
        self.assertEqual(self.latest()["status"],"invalidated")
        self.step()
        state,mid,raw=self.rows()[0]
        self.assertEqual((state,mid),("observed",m["mission_id"]))
        self.assertEqual(decode(raw)["status"],"invalidated")
        self.assertFalse(decode(raw)["semantic_certification"])

    def test_b05_expiry_and_identity_binding(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        self.step()
        m=self.latest()
        self.bridge.observe(lambda origin:{**m,"owner_user_id":999,"status":"completed"})
        self.assertIsNone(self.rows()[0][2])
        self.now=m["expires_at"]
        self.step()
        state,mid,raw=self.rows()[0]
        self.assertEqual(state,"observed")
        self.assertEqual(decode(raw)["status"],"expired")
        self.assertEqual(mid,m["mission_id"])
        self.assertIsNone(self.bridge.claim(self.gen,self.owners))

    def test_b06_policy_and_scope_cannot_be_bypassed(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        claim=self.bridge.claim(self.gen,self.owners)
        p=self.host._mission_policy(self.gen)
        req=MissionRequest("demo",2,12,1,1,"Implement boundary check",("Handle boundary input",))
        def create(policy,request=req,owner=42):
            return self.host.missions.create(request,owner_user_id=owner,message_id=None,policy=policy,
                arm_cognition=True,admission_preview=True,execution_grant=True,arm_review=True,
                integration=True,format_recovery=True,autonomous=True,auto_completion=True,
                auto_evidence=True,shared_origin=claim["origin"])
        with self.assertRaisesRegex(MissionRejected,"shared_origin_denied"):
            create(replace(p,dynamic_origins=frozenset(),shared_work_enabled=True))
        with self.assertRaisesRegex(MissionRejected,"shared_origin_denied"):
            create(p,replace(req,max_tasks=2))
        with self.assertRaisesRegex(MissionRejected,"shared_origin_denied"):
            create(replace(p,owners=frozenset({42,99})),owner=99)
        self.assertIsNone(self.latest())

    def test_b07_stale_context_and_disabled_executor(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        self.now+=121
        self.step()
        self.assertEqual(self.rows(),[])
        self.tick(self.a,{"action":"wait"})
        self.host.config.mission_execution_enabled=False
        self.step()
        self.assertEqual(self.rows(),[])
        self.assertIsNone(self.latest())

    def test_b08_acknowledgement_of_remote_dependency_is_not_native_evidence(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        # Construct a controlled ledger observation of a completed remote
        # analysis and an accepted local dependent offer; no native proof.
        with closing(self.a.store.connect()) as db,db:
            oid=self.m["id"]
            cid,raw=db.execute("SELECT id,body FROM dynamic_commitments WHERE objective_id=?",(oid,)).fetchone()
            c=decode(raw)
            dep="d"*32
            remote=dict(id=dep,proposer="ragna",offer=dict(performer="silverwolf",mode="analysis",goal="Analyze",
                criteria=["Report"],paths=[],dependencies=[],deadline=1900,supersedes=None),
                state="acknowledged",last_event_id="e"*32,report=dict(status="completed",summary="Claim",
                head_sha=None,evidence_sha256="a"*64))
            db.execute("INSERT INTO dynamic_commitments VALUES (?,?,?)",(oid,dep,encode(remote)))
            c["offer"]["dependencies"]=[dep]
            db.execute("UPDATE dynamic_commitments SET body=? WHERE objective_id=? AND id=?",(encode(c),oid,cid))
        self.step()
        self.assertEqual(self.rows(),[])
        self.assertIsNone(self.latest())
 
    def test_b09_seal_replay_and_stale_policy_cannot_create_mission(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        claim=self.bridge.claim(self.gen,self.owners)
        origin=claim["origin"]
        policy=self.host._mission_policy(self.gen)
        self.assertTrue(self.host.missions.seal_uncreated_dynamic_origin(origin))
        # Crash after native seal, before dynamic result acknowledgement.
        self.bridge=DynamicNative(self.a)
        self.host.dynamic_native=self.bridge
        self.step()
        self.assertEqual(decode(self.rows()[0][2])["status"],"not_started")
        self.assertIsNone(self.latest())
        self.assertTrue(self.host.missions.seal_uncreated_dynamic_origin(origin))
        self.assertNotIn(encode(origin).decode("utf-8"),self.host._mission_policy(self.gen).dynamic_origins)
        req=MissionRequest("demo",2,12,1,1,"Implement boundary check",("Handle boundary input",))
        with self.assertRaisesRegex(MissionRejected,"shared_origin_used"):
            self.host.missions.create(req,owner_user_id=42,message_id=None,policy=policy,
                arm_cognition=True,admission_preview=True,execution_grant=True,arm_review=True,
                integration=True,format_recovery=True,autonomous=True,auto_completion=True,
                auto_evidence=True,shared_origin=origin)
        self.assertIsNone(self.latest())

    def test_b10_unexplained_index_is_not_absence(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        claim=self.bridge.claim(self.gen,self.owners)
        origin=claim["origin"]
        with closing(self.host.journal._connect()) as db,db:
            db.execute("""CREATE TABLE IF NOT EXISTS mission_shared_origins (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, origin TEXT UNIQUE NOT NULL, mission_id TEXT UNIQUE)""")
            db.execute("INSERT INTO mission_shared_origins(origin) VALUES (?)",(encode(origin).decode("utf-8"),))
        self.step()
        self.assertEqual(self.rows(),[("claimed",None,None)])
        self.assertIsNone(self.latest())
        self.assertIsNone(self.bridge.claim(self.gen,self.owners))

    def test_b11_existing_mission_is_never_sealed(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        self.step()
        m=self.latest()
        self.assertFalse(self.host.missions.seal_uncreated_dynamic_origin(m["shared_origin"]))
        self.assertEqual(self.host.missions.by_shared_origin(m["shared_origin"])["mission_id"],m["mission_id"])
        self.assertEqual(self.rows(),[("launched",m["mission_id"],None)])

    def test_b12_seal_failure_preserves_reservation(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        self.assertIsNotNone(self.bridge.claim(self.gen,self.owners))
        with patch.object(self.host.missions,"seal_uncreated_dynamic_origin",side_effect=OSError("journal unavailable")):
            with self.assertRaises(OSError):
                self.step()
        self.assertEqual(self.rows(),[("claimed",None,None)])
        self.assertIsNone(self.bridge.claim(self.gen,self.owners))
