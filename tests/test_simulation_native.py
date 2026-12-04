"""NA-08.9.5.2: real Host bridge, MissionStore and worker ledger.

External worker returns, Git objects and cognitive decisions are fixtures.
No synthetic completed native mission is injected into the shared store.
"""
from contextlib import closing, ExitStack
import base64
import json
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
from mission_goal_evaluation import build_contract
from mission_continuation import digest
from mission_auto_evidence import readiness
from verification_routing import admit_plan
from test_execution_evidence import normalize_rows
from artifact_registry import register_artifacts
import mission_regression
import mission_snapshot
import mission_source_evidence
import mission_scope_evidence
from collaboration_tasks import origin_for
from collaboration_protocol import manifest_digest
import collaboration_tasks as tasks
from simulation_mission import MissionLab
from simulation_lab import BASE, REPO, propose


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

    def finish_worker(self,mid,d,wid,*,verified=False):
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
        self.persist_worker(mid,d["branch"],wid,sha,verified=verified)
        self.missions.finish_dispatch(mid,work_status="completed")
        if self.missions.collect_results(self.work.feedback_snapshot)!=1:
            raise AssertionError("result not collected")
        self.lab.record(self.node.actor,"native_worker_observation_fixture",mission_id=mid,head_sha=sha)
        return sha

    def identity(self,repo,sha,*,permitted):
        if repo!=REPO or not permitted():
            return None
        c=self.lab.github.commits.get(sha)
        return dict(sha=c["sha"],tree=c["tree"]["sha"],
                    parents=[x["sha"] for x in c["parents"]]) if c else None

    def tree(self,repo,sha,*,permitted):
        if repo!=REPO or not permitted():
            return None
        rows=deepcopy(self.lab.github.trees.get(sha))
        if rows is not None:
            for e in rows.values():
                if e["type"]=="blob":
                    e["size"]=self.lab.github.blobs[e["sha"]]["size"]
        return rows

    def read_blob(self,repo,sha,*,permitted,**kwargs):
        if repo!=REPO or not permitted():
            return None
        value=self.lab.github.blobs.get(sha)
        return base64.b64decode(value["content"],validate=True) if value else None

    def read_head(self,repo,branch,*,permitted):
        return self.lab.github.refs.get(branch) if repo==REPO and permitted() else None

    def persist_worker(self,mid,branch,wid,sha,*,verified):
        # Only external observations are supplied. WorkState and the journal
        # apply their actual normalization and evidence binding.
        result=dict(developer_status="ready",remote_verified=True,repository=REPO,
                    branch=branch,commit_sha=sha)
        if verified:
            workspace=dict(status="prepared",commit_sha=sha,
                workspace_id=f"bot-{self.node.owner}-work-{wid}-"+"a"*32,
                reason="",observed_at="2026-12-04T00:00:00+00:00")
            execution=dict(status="passed",commit_sha=sha,workspace_id=workspace["workspace_id"],
                preset="unittest",exit_code=0,tests_run=1,elapsed_ms=1,
                observed_at=workspace["observed_at"])
            execution["test_details"]=normalize_rows(
                [dict(test_id="fixture.Tests.test_utility",outcome="passed")],execution)
            plan=admit_plan(dict(route="local",preset="unittest",reason="fixture"),sha,
                {"local_presets":["unittest"]})
            reqs=[dict(source="github_repository",path=path,required=True,delivery="link")
                  for path in self.origin()["paths"]]
            with patch("feedback_loop.read_commit_identity",side_effect=self.identity), \
                 patch("artifact_registry._tree_entries",side_effect=self.tree):
                artifacts=register_artifacts(reqs,REPO,sha,enabled=True,verified_final=True,
                    permitted=lambda:True)
            if not artifacts or any(x["status"]!="available" for x in artifacts):
                raise AssertionError("fixture artifact not observed")
            result.update(verification=plan,workspace=workspace,execution=execution,artifacts=artifacts)
        self.work.finalize(wid,"completed",1,"fixture return",result=result)

    def review_finish(self,*,second=False):
        p=self._mission_policy()
        decision=dict(action="propose_finish",reason="Fixture stopping proposal",task="")
        if second:
            m=self.missions.claim_accumulated_review(p)
            if not m or not self.missions.finish_accumulated_review(m["mission_id"],
                m["accumulated_review"]["checkpoint"]["event_id"],p,decision=decision):
                raise AssertionError("second review not admitted")
        else:
            m=self.missions.claim_review(p)
            if not m or not self.missions.finish_review(m["mission_id"],m["review"]["event_id"],
                p,decision=decision):
                raise AssertionError("initial review not admitted")

    def acquire_evidence(self):
        p=self._mission_policy()
        def permitted():
            return self.control.permits(p.generation)
        # Replace readers, NOT evidence checkpoint builders or admission gates.
        with ExitStack() as stack:
            for module in ("mission_regression","mission_snapshot",
                           "mission_source_evidence","mission_scope_evidence"):
                stack.enter_context(patch(module+".read_commit_identity",side_effect=self.identity))
                stack.enter_context(patch(module+"._tree_entries",side_effect=self.tree))
            stack.enter_context(patch("mission_snapshot.read_head",side_effect=self.read_head))
            stack.enter_context(patch("mission_source_evidence.read_blob",side_effect=self.read_blob))
            while (cp:=self.missions.claim_regression(p)) is not None:
                o,why=mission_regression.observe(cp,permitted=permitted)
                if not o or not self.missions.finish_regression(cp,p,observation=o):
                    raise AssertionError("regression unavailable: "+why)
            cp=self.missions.claim_snapshot(p)
            if not cp:
                raise AssertionError("snapshot claim absent")
            o,why=mission_snapshot.observe(cp,permitted=permitted)
            if not o or not self.missions.finish_snapshot(cp,p,observation=o):
                raise AssertionError("snapshot unavailable: "+why)
            m=self.latest()
            args=dict(owner_user_id=m["owner_user_id"],message_id=m["message_id"],
                      policy=p,projects={"demo"},automatic=True)
            cp=self.missions.claim_source_evidence(m["mission_id"],**args)
            if not cp:
                raise AssertionError("source claim absent")
            o,why=mission_source_evidence.observe(cp,permitted=permitted)
            if not o or not self.missions.finish_source_evidence(cp,p,projects={"demo"},observation=o):
                raise AssertionError("source unavailable: "+why)
            req=self.missions.claim_scope_evidence(m["mission_id"],**args)
            if not req:
                raise AssertionError("scope claim absent: "+readiness(self.latest()))
            o,why=mission_scope_evidence.observe(req,permitted=permitted)
            if not o or not self.missions.finish_scope_evidence(req,p,projects={"demo"},observation=o):
                raise AssertionError("scope unavailable: "+why)
        m=self.latest()
        if readiness(m)!="ready":
            raise AssertionError("evidence not ready: "+readiness(m))
        self.lab.record(self.node.actor,"native_evidence_fixture",head_sha=m["integration"]["head_sha"],
                        contract_sha256=build_contract(m)["contract_sha256"])

    def assess(self,status="satisfied"):
        p=self._mission_policy()
        m=self.missions.claim_goal_evaluation(p)
        if not m:
            raise AssertionError("goal claim absent")
        c=build_contract(m)
        response=dict(schema_version=1,manifest_sha256=c["manifest_sha256"],
            contract_sha256=c["contract_sha256"],criteria=[
                dict(criterion_id=x["criterion_id"],status=status,reason="Scripted assessment",
                     evidence_ids=[] if status=="unknown" else ["F01"]) for x in c["criteria"]])
        if not self.missions.finish_goal_evaluation(m["mission_id"],m["goal_evaluation"]["request"],
                                                   p,text=json.dumps(response)):
            raise AssertionError("assessment not recorded")
        return self.latest()

    def complete(self):
        p=self._mission_policy()
        req=self.missions.claim_completion(p,idle=True,mode="automatic")
        if not req:
            raise AssertionError("formal completion claim absent")
        head=self.read_head(REPO,req["identity"]["branch"],permitted=lambda:True)
        out=self.missions.finish_completion(req,p,idle=True,head=head,observed_at=self.lab.now)
        if not out or out["state"]!="completed":
            raise AssertionError("formal completion blocked")
        m=self.latest()
        self.lab.record(self.node.actor,"native_completed",mission_id=m["mission_id"],
                        head_sha=head,completion_sha256=m["completion"]["completion_sha256"])
        return m

    def repair_second(self):
        p=self._mission_policy()
        m=self.missions.reserve_autonomous_second(p,AdmissionFacts(True,False,{"status":"idle"}))
        if not m or not m.get("semantic_repair"):
            raise AssertionError("semantic repair not admitted")
        t=m["second_task"]
        mid=m["mission_id"]
        branch=t["branch"]
        wid=self.work.start("demo",repository=REPO,branch=branch,proposal_id=t["proposal_sha256"],
            task=t["task"],delegation="direct",mission_id=mid)
        if not self.missions.bind_second_task(mid,branch,wid) or not self.missions.begin_worker_turn(mid,wid,p):
            raise AssertionError("repair worker not admitted")
        git=self.lab.github
        parent=t["base_sha"]
        if git.refs[branch]!=parent:
            raise AssertionError("fixture head changed")
        entries=deepcopy(git.trees[git.commits[parent]["tree"]["sha"]])
        path,=self.origin()["paths"]
        entries[path]["sha"]=git.blob("def utility():\n    return 2\n")
        tree=git.make_tree(entries)
        sha=git.make_commit(tree,[parent],"fixture semantic repair")
        git.refs[branch]=sha
        self.missions.record_worker_return(mid,second=True)
        if not self.missions.record_lineage(mid,wid,p,branch=branch,
                identity=dict(sha=sha,tree=tree,parents=[parent])):
            raise AssertionError("repair lineage not admitted")
        self.persist_worker(mid,branch,wid,sha,verified=True)
        self.missions.finish_second_task(mid,work_status="completed")
        if self.missions.collect_results(self.work.feedback_snapshot)!=1:
            raise AssertionError("repair result not collected")
        self.review_finish(second=True)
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

    def test_v08_combined_faults_real_native_to_shared_completion(self):
        tmp=tempfile.TemporaryDirectory(prefix="agentrelay-combined-")
        self.addCleanup(tmp.cleanup)
        lab=MissionLab(tmp.name)
        lab.join()
        lab.a.queue("invalid JSON",propose)
        self.assertTrue(lab.a.cognize())
        lab.a.restart()
        self.assertTrue(lab.a.cognize())
        self.assertEqual(lab.a.calls[-1]["recovery"]["attempt"],1)
        proposed,=lab.a.store.pending()
        lab.github.fault[lab.a.actor]="after"
        lab.transfer(lab.a,lab.b)
        lab.a.restart()
        lab.a.sync()
        self.assertEqual(lab.github.posts[proposed["event_id"]],1)
        lab.accept()
        a,b=NativeNode(lab,lab.a),NativeNode(lab,lab.b)
        # Real native grant commits, then shared acknowledgement is lost.
        with patch("collaboration_tasks.launch_result",side_effect=OSError("fixture lost ack")):
            with self.assertRaises(OSError):
                a.tick()
        mid=a.latest()["mission_id"]
        a.node.restart()
        a.reopen()
        a.tick()
        self.assertEqual(a.node.plan()["mission_id"],mid)
        b.tick()
        completed={}
        for n in (a,b):
            sha=n.finish_worker(*n.dispatch(),verified=True)
            n.review_finish()
            n.acquire_evidence()
            self.assertTrue(n.assess()["goal_evaluation"]["evaluation"]["all_satisfied"])
            m=n.complete()
            self.assertEqual(m["completion"]["head_sha"],sha)
            n.tick()
            result=n.node.plan()["result"]
            self.assertEqual(result["completion_sha256"],m["completion"]["completion_sha256"])
            self.assertEqual(result["head_sha"],sha)
            completed[n.node.actor]=m
        lab.transfer(lab.a,lab.b)
        lab.transfer(lab.b,lab.a)
        for node in (lab.a,lab.b):
            self.assertEqual(node.plan()["peer_result"]["completion_sha256"],
                completed[node.peer]["completion"]["completion_sha256"])
            lab.review(node)
        lab.github.lose_result_ref=True
        lab.pump_integration(rounds=2)
        self.assertIn(lab.result_branch,lab.github.refs)
        lab.a.restart()
        a.reopen()
        lab.pump_integration()
        for node in (lab.a,lab.b):
            lab.goal(node)
        lab.pump_completion()
        state,done=lab.result(lab.a)
        self.assertEqual(state,"completed")
        self.assertEqual((state,done),lab.result(lab.b))
        self.assertEqual(done["checkpoint"]["task_heads"],
            {actor:m["completion"]["head_sha"] for actor,m in completed.items()})
        self.assertEqual(lab.github.refs["main"],BASE["sha"])
        self.assertTrue(all(x==1 for x in lab.github.effects.values()))
        for n in (a,b):
            self.assertEqual(self.count_grants(n),1)
            n.reopen()
            self.assertEqual(n.latest()["completion"],completed[n.node.actor]["completion"])
            n.tick()
            self.assertIsNone(n.node.claim_launch())

    def test_v09_unknown_native_goal_never_publishes_completion(self):
        lab,a,b=self.lab()
        a.tick()
        a.finish_worker(*a.dispatch(),verified=True)
        a.review_finish()
        a.acquire_evidence()
        m=a.assess("unknown")
        self.assertFalse(m["goal_evaluation"]["evaluation"]["all_satisfied"])
        self.assertIsNone(a.missions.claim_completion(a._mission_policy(),idle=True,mode="automatic"))
        self.assertIsNone(a.missions.reserve_autonomous_second(a._mission_policy(),
            AdmissionFacts(True,False,{"status":"idle"})))
        a.tick()
        self.assertIsNone(a.node.plan()["result"])
        self.assertEqual(a.node.store.pending(),[])
        lab.pump_integration()
        self.assertNotIn(lab.result_branch,lab.github.refs)
        self.assertEqual(lab.model_calls,[])

    def test_v10_real_first_task_repair_and_publish_new_epoch(self):
        lab,a,b=self.lab()
        a.tick()
        old_sha=a.finish_worker(*a.dispatch(),verified=True)
        a.review_finish()
        a.acquire_evidence()
        old=a.assess("partial")
        self.assertIsNone(a.missions.claim_completion(a._mission_policy(),idle=True,mode="automatic"))
        new_sha=a.repair_second()
        self.assertNotEqual(old_sha,new_sha)
        self.assertIsNone(a.missions.claim_goal_evaluation(a._mission_policy()))
        self.assertFalse(a.latest().get("source_evidence"))
        a.acquire_evidence()
        final=a.assess()
        self.assertEqual(final["used_decisions"],old["used_decisions"]+2)
        self.assertEqual(final["used_tasks"],2)
        self.assertEqual(final["semantic_repair"]["parent_sha"],old_sha)
        self.assertEqual(final["semantic_repair"]["evaluation_debits"],1)
        self.assertEqual(final["goal_evaluation"]["request"]["head_sha"],new_sha)
        self.assertNotEqual(final["goal_evaluation"]["request"]["contract_sha256"],
                            old["goal_evaluation"]["request"]["contract_sha256"])
        m=a.complete()
        a.tick()
        self.assertEqual(a.node.plan()["result"]["head_sha"],new_sha)
        self.assertEqual(a.node.plan()["result"]["completion_sha256"],m["completion"]["completion_sha256"])
        lab.transfer(a.node,b.node)
        self.assertEqual(b.node.plan()["peer_result"]["head_sha"],new_sha)
        self.assertEqual(self.count_grants(a),1)
