"""NA-08.9.5.2: real Host bridge, MissionStore and worker ledger.

External worker returns, Git objects and cognitive decisions are fixtures.
No synthetic completed native mission is injected into the shared store.
"""
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch
import tempfile
import unittest

from agent_relay import AgentRelay
from agent_events import EventJournal
from local_codex import WorkState
from mission_state import MissionStore, MissionPolicy, MissionRejected
from mission_admission import AdmissionFacts
from mission_semantic_repair import POLICY
from collaboration_tasks import origin_for
from collaboration_protocol import manifest_digest
import collaboration_tasks as tasks
from simulation_mission import MissionLab
from simulation_lab import BASE, REPO


class NativeNode:
    """A local native runtime attached to one real collaboration store."""
    def __init__(self,lab,node):
        self.lab,self.node=lab,node
        self.journal=EventJournal(node.root/"native.db",f"bot-{node.owner}")
        self.work=WorkState(str(node.root/"native-work.json"),event_journal=self.journal)
        self.reopen()
        self.config=SimpleNamespace(action_mode="execute",mission_cognition_enabled=True,
                                    work_executor="github")
        self.mission_cognition=object()

    @property
    def control(self):
        return self.node.control

    def _mission_policy(self,generation=None):
        return MissionPolicy(frozenset(self.node.owners),{"demo":REPO},-123,
            self.node.generation if generation is None else generation,
            execution_enabled=True,shared_work_enabled=True,shared_integration_enabled=True,
            shared_revision_enabled=True,semantic_repair_enabled=True)

    def _test_evidence_projects(self):
        return {"demo"}

    _colab_work_policy=AgentRelay._colab_work_policy

    def reopen(self):
        self.missions=MissionStore(self.journal,clock=lambda:self.lab.now)

    def tick(self):
        # Host bridge uses wall time to calculate the original deadline tail.
        with patch("agent_relay.time.time",return_value=self.lab.now):
            AgentRelay._tick_shared_work(self,self.node.dialogues,self.node.generation)

    def latest(self):
        return self.missions.latest(self._mission_policy())

    def origin(self):
        return origin_for(self.lab.manifest,self.node.plan()["plan"],self.node.actor)

    def dispatch(self):
        p=self._mission_policy()
        m=self.missions.claim_cognition(p)
        if m is None:
            raise AssertionError("no initial cognition")
        mid=m["mission_id"]
        decision=dict(action="propose_task",reason="Fixture implementation",
                      task="Implement assigned utility and tests")
        if not self.missions.finish_cognition(mid,p,decision=decision):
            raise AssertionError("fixture cognition not admitted")
        reserved=self.missions.reserve_dispatch(p,AdmissionFacts(True,False,{"status":"idle"}))
        if reserved is None:
            raise AssertionError("no dispatch")
        d=reserved["dispatch"]
        wid=self.work.start("demo",repository=REPO,branch=d["branch"],
            proposal_id=d["proposal_sha256"],task=decision["task"],delegation="direct",mission_id=mid)
        if not self.missions.bind_dispatch(mid,d["branch"],wid):
            raise AssertionError("no worker binding")
        return mid,d,wid

    def finish_worker(self,mid,d,wid):
        p=self._mission_policy()
        origin=self.origin()
        if not self.missions.pin_initial_base(mid,wid,p,base_ref=origin["base"]["ref"],
                base_sha=origin["base"]["sha"],base_tree=self.lab.github.base_tree):
            raise AssertionError("base not admitted")
        if not self.missions.begin_worker_turn(mid,wid,p):
            raise AssertionError("worker not admitted")
        sha=self.lab.github.worker_commit(origin,d["branch"],"def utility():\n    return 1\n")
        self.missions.record_worker_return(mid)
        tree=self.lab.github.commits[sha]["tree"]["sha"]
        if not self.missions.record_lineage(mid,wid,p,branch=d["branch"],
                identity=dict(sha=sha,tree=tree,parents=[origin["base"]["sha"]])):
            raise AssertionError("lineage not admitted")
        self.work.finalize(wid,"completed",1,"fixture return",result=dict(developer_status="ready",
            remote_verified=True,repository=REPO,branch=d["branch"],commit_sha=sha))
        self.missions.finish_dispatch(mid,work_status="completed")
        if self.missions.collect_results(self.work.feedback_snapshot)!=1:
            raise AssertionError("result not collected")
        self.lab.record(self.node.actor,"native_worker_observation_fixture",mission_id=mid,head_sha=sha)
        return sha


class NativeBridgeTests(unittest.TestCase):
    def lab(self):
        tmp=tempfile.TemporaryDirectory(prefix="agentrelay-native-")
        self.addCleanup(tmp.cleanup)
        lab=MissionLab(tmp.name)
        lab.agree()
        return lab,NativeNode(lab,lab.a),NativeNode(lab,lab.b)

    def count_grants(self,n):
        with closing(n.journal._connect()) as db:
            return db.execute("SELECT count(*) FROM missions").fetchone()[0]

    def test_v01_real_independent_grants_and_dispatch(self):
        lab,a,b=self.lab()
        for n,path in ((a,"a.py"),(b,"b.py")):
            n.tick()
            m=n.latest()
            self.assertEqual(m["shared_origin"],n.origin())
            self.assertEqual(m["shared_origin"]["paths"],[path])
            self.assertEqual(m["shared_origin"]["base"],BASE)
            self.assertEqual(m["semantic_repair_policy"],POLICY)
            self.assertEqual(m["expires_at"],lab.manifest["deadline"]-300)
            self.assertGreater(m["message_id"],1<<62)
            self.assertEqual(n.node.plan()["mission_id"],m["mission_id"])
            self.assertFalse(m["merge_allowed"])
            self.assertFalse(m["peer_delegation_allowed"])
            n.tick()
            self.assertEqual(self.count_grants(n),1)
            mid,d,wid=n.dispatch()
            p=n._mission_policy()
            self.assertFalse(n.missions.pin_initial_base(mid,wid,p,base_ref=BASE["ref"],
                base_sha="f"*40,base_tree=lab.github.base_tree))
            sha=n.finish_worker(mid,d,wid)
            m=n.latest()
            self.assertEqual(m["integration"]["head_sha"],sha)
            self.assertEqual(m["status"],"active")
            self.assertEqual(m["used_tasks"],1)
            self.assertEqual(m["used_worker_turns"],1)
            self.assertIsNone(n.missions.reserve_dispatch(p,AdmissionFacts(True,False,{"status":"idle"})))
            n.tick()
            self.assertIsNone(n.node.plan()["result"])  # worker return is not goal completion
            self.assertEqual(n.node.store.pending(),[])
            self.assertEqual(n.missions.by_shared_origin(n.origin())["mission_id"],mid)
            foreign=deepcopy(n.origin())
            foreign["actor"]=n.node.peer
            self.assertIsNone(n.missions.by_shared_origin(foreign))
        self.assertNotEqual(a.latest()["mission_id"],b.latest()["mission_id"])
        self.assertNotEqual(a.journal.path,b.journal.path)

    def test_v02_crash_after_native_create_before_shared_ack(self):
        lab,a,b=self.lab()
        with patch("collaboration_tasks.launch_result",side_effect=OSError("fixture crash after commit")):
            with self.assertRaises(OSError):
                a.tick()
        original=a.latest()
        self.assertEqual(a.node.plan()["launch"],"claimed")
        self.assertIsNone(a.node.plan()["mission_id"])
        a.node.restart()
        a.reopen()
        a.tick()
        self.assertEqual(a.node.plan()["launch"],"launched")
        self.assertEqual(a.node.plan()["mission_id"],original["mission_id"])
        self.assertEqual(a.latest(),original)
        self.assertEqual(self.count_grants(a),1)
        a.tick()
        self.assertEqual(self.count_grants(a),1)
        self.assertIsNone(a.node.claim_launch())

    def test_v03_crash_before_native_create_never_invents_grant(self):
        lab,a,b=self.lab()
        claim=a.node.claim_launch()
        self.assertIsNotNone(claim)
        a.node.restart()
        a.reopen()
        a.tick()
        self.assertIsNone(a.latest())
        self.assertEqual(a.node.plan()["launch"],"claimed")
        self.assertIsNone(a.node.plan()["result"])
        self.assertEqual(self.count_grants(a),0)

    def test_v04_native_expiry_and_revocation_are_not_completion(self):
        for revoked in (True,False):
            with self.subTest(revoked=revoked):
                lab,a,b=self.lab()
                a.tick()
                b.tick()
                original=a.latest()
                if revoked:
                    self.assertTrue(a.missions.revoke(original["mission_id"],owner_user_id=a.node.owner,
                        policy=a._mission_policy()))
                else:
                    lab.advance(original["expires_at"]-lab.now)
                terminal=a.latest()  # actual local policy refresh
                expected="revoked" if revoked else "expired"
                self.assertEqual(terminal["status"],expected)
                a.tick()
                event,=a.node.store.pending()
                self.assertEqual(event["type"],"shared.task.result")
                self.assertEqual(event["payload"]["status"],expected)
                self.assertIsNone(event["payload"]["completion_sha256"])
                lab.transfer(a.node,b.node)
                self.assertEqual(b.node.plan()["peer_result"]["status"],expected)
                a.tick()
                self.assertEqual(a.node.store.pending(),[])
                self.assertEqual(self.count_grants(a),1)

    def test_v05_interrupted_native_dispatch_cannot_be_reserved_again(self):
        lab,a,b=self.lab()
        a.tick()
        a.dispatch()
        a.node.restart()
        a.reopen()
        a.missions.recover_dispatch()
        after=a.latest()
        self.assertEqual(after["dispatch"]["state"],"interrupted")
        self.assertEqual(after["used_tasks"],1)
        self.assertEqual(after["used_worker_turns"],1)
        self.assertIsNone(a.missions.reserve_dispatch(a._mission_policy(),
            AdmissionFacts(True,False,{"status":"idle"})))
        a.tick()
        self.assertEqual(self.count_grants(a),1)
        self.assertIsNone(a.node.plan()["result"])

    def test_v06_stop_invalidates_native_grant_without_shared_publication(self):
        lab,a,b=self.lab()
        a.tick()
        a.node.control.stop()
        self.assertEqual(a.latest()["status"],"invalidated")
        a.tick()
        self.assertEqual(a.node.plan()["result"]["status"],"invalidated")
        self.assertEqual(a.node.store.pending(),[])
        self.assertIsNone(a.missions.claim_cognition(a._mission_policy()))
        self.assertEqual(self.count_grants(a),1)
