"""SEC-02f5f: full local journal lifecycle with controlled external effects.

No real GitHub mutations, provider calls or repository code execution.
Unlike the component fixtures, this test does not replace the mission
projection, checkpoint derivation, manifest, contract or completion gate.
"""
from contextlib import closing
import json
from unittest import TestCase
from unittest.mock import patch

from agent_events import transition_event
from collaboration_dynamic_evidence import project
from mission_continuation import digest
from mission_manifest import build_manifest
from mission_regression import compare_trees
from mission_remote_acquisition import Acquisition
from mission_remote_evidence import read_checkpoint
from mission_remote_goal import read_contract
from mission_remote_goal_state import RemoteGoal
from mission_source_evidence import git_blob,text_record
from mission_state import MissionStore
from verification_routing import admit_plan
import test_mission_gateway_loop as fixture


class RemoteLifecycleTests(TestCase):
    def make_loop(self):
        f=fixture.DeveloperLoopTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        return f

    def setUp(self):
        f=self.make_loop()
        self.f=f
        self.store=f.f.store
        self.policy=f.f.policy
        self.b=f.b
        self.mid=self.b.mission_id
        self.projects={"demo":(self.b.grant.repository,self.b.grant.repository_id)}
        self.raw=b"def boundary(x):\n    return x >= 0\n"
        path=self.b.grant.paths[0]
        replies=iter([json.dumps(dict(action="read_file",path=path)),
            json.dumps(dict(action="commit_files",edits=[
                dict(path=path,mode="replace",text=self.raw.decode())]))])
        result=f.run_loop(lambda _:next(replies))
        self.assertEqual(result.state,"commit_observed")
        self.head=result.commit_sha
        self.tree=result.tree_sha
        self.store.record_worker_return(self.mid)
        self.assertTrue(self.store.record_lineage(self.mid,self.b.work_id,self.policy,
            branch=self.b.grant.branch,identity=dict(sha=self.head,tree=self.tree,
            parents=[self.b.grant.base_sha])))
        # Controlled provider outcome, delivered via the actual journal
        # consumer, not via an override of MissionStore's projection.
        report=dict(developer_status="ready",remote_verified=True,
            repository=self.b.grant.repository,branch=self.b.grant.branch,commit_sha=self.head,
            verification=admit_plan(dict(route="cloud",reason="Fixture"),self.head,{"cloud_ci":True}),
            ci=dict(status="passed",commit_sha=self.head,run_ids=[17],run_count=1,
                    observed_at="2026-12-05T13:08:00+00:00"))
        snapshot=dict(id=self.b.work_id,mission_id=self.mid,project="demo",stage=1,
            repository=self.b.grant.repository,branch=self.b.grant.branch,status="completed",
            result=report,pending_count=0)
        journal=self.store.journal
        journal.append([transition_event(journal.agent_id,snapshot)])
        self.store.finish_dispatch(self.mid,work_status="completed")
        self.assertEqual(self.store.collect_results(lambda _:snapshot),1)
        m=self.store.latest(self.policy)
        self.assertEqual(m["integration"]["head_sha"],self.head)
        def leaf(path,blob):
            return dict(path=path,type="blob",mode="100644",sha=blob)
        before={path:leaf(path,f.blob),"test_a.py":leaf("test_a.py","f"*40)}
        after={**before,path:leaf(path,git_blob(self.raw))}
        comparison=compare_trees(before,after)
        reg=self.store.claim_regression(self.policy)
        self.assertIsNotNone(reg)
        self.assertTrue(self.store.finish_regression(reg,self.policy,observation=comparison))
        snap=self.store.claim_snapshot(self.policy)
        self.assertIsNotNone(snap)
        self.assertTrue(self.store.finish_snapshot(snap,self.policy,observation=dict(
            head_state="matched_at_both_reads",head_before=self.head,head_after=self.head,
            comparison=comparison,required_artifacts=[])))
        m=self.store.latest(self.policy)
        manifest=build_manifest(m)
        self.assertEqual(manifest["coverage"],"observed",manifest["gaps"])
        with closing(journal._connect()) as db:
            self.assertIsNotNone(read_checkpoint(db,m),"real gateway checkpoint did not derive")
        self.assertIsNone(self.store.claim_review(self.policy,remote_projects=self.projects))
        acquisition=Acquisition(self.store)
        cp=acquisition.claim(self.policy,self.projects)
        self.assertIsNotNone(cp)
        self.assertTrue(acquisition.live(cp,self.policy,self.projects))
        self.assertIsNone(self.store.claim_review(self.policy,remote_projects=self.projects))
        s=cp["source_request"]
        source=dict(schema_version=1,request_sha256=digest(s),commit_sha=self.head,
                    total_bytes=len(self.raw),files=[text_record(path,git_blob(self.raw),self.raw)])
        obs=dict(checkpoint_sha256=cp["checkpoint_sha256"],source=source,ci=cp["ci"],
                 execution_authorized=False,semantic_certification=False)
        self.assertTrue(acquisition.finish(cp,self.policy,self.projects,observation=obs,permitted=True))
        if getattr(self,"defer_review",False):
            return
        review=self.store.claim_review(self.policy,remote_projects=self.projects)
        self.assertIsNotNone(review)
        event=review["review"]["event_id"]
        context=acquisition.review_context(self.mid,event,self.policy,self.projects)
        self.assertEqual(context["state"],"observed")
        self.assertEqual(context["source_files"],source["files"])
        action=getattr(self,"fixture_review_action","propose_finish")
        self.assertTrue(self.store.finish_review(self.mid,event,self.policy,
            decision=dict(action=action,reason="Fixture review",task="")))
        if action!="propose_finish":
            return
        m=self.store.latest(self.policy)
        with closing(journal._connect()) as db:
            self.assertEqual(read_checkpoint(db,m),cp)
            c=read_contract(db,m)
        self.assertIsNotNone(c,"real remote goal contract did not derive")
        self.goal_contract=c
        if getattr(self,"defer_goal",False):
            return
        lane=RemoteGoal(self.store)
        req=lane.claim(self.policy,self.projects)
        self.assertIsNotNone(req)
        self.assertIn("RF01",lane.prompt_for(req,self.policy,self.projects))
        response=json.dumps(dict(schema_version=1,manifest_sha256=c["manifest_sha256"],
            contract_sha256=c["contract_sha256"],criteria=[dict(criterion_id=x["criterion_id"],
                status="satisfied",reason="Controlled source assessment",evidence_ids=["RF01","RQ01"])
                for x in c["criteria"]]))
        self.assertTrue(lane.finish(req,self.policy,self.projects,text=response,permitted=True))
        self.assertEqual(self.store.latest(self.policy)["remote_goal"]["state"],"observed")
        self.assertEqual(self.store.latest(self.policy)["used_decisions"],3)

    def claim(self):
        self.assertIsNone(self.store.claim_completion(self.policy,idle=True,mode="automatic"))
        req=self.store.claim_completion(self.policy,idle=True,mode="automatic",remote_projects=self.projects)
        self.assertIsNotNone(req)
        self.assertTrue(self.store.completion_claim_live(req,self.policy,idle=True,remote_projects=self.projects))
        self.assertIsNone(self.store.claim_completion(self.policy,idle=True,mode="automatic",remote_projects=self.projects))
        return req

    def test_atomic_complete_and_redacted_report(self):
        req=self.claim()
        result=self.store.finish_completion(req,self.policy,idle=True,head=self.head,
            observed_at=int(self.store.clock()),remote_projects=self.projects)
        self.assertEqual(result["state"],"completed")
        m=self.store.latest(self.policy)
        self.assertEqual(m["status"],"completed")
        self.assertEqual(m["completion"]["completion_sha256"],result["completion_sha256"])
        self.assertEqual(m["completion"]["completion_kind"],"host_admitted_remote_model_assessment")
        self.assertFalse(m["completion"]["semantic_certification"])
        self.assertEqual((m["used_decisions"],m["used_tasks"],m["used_worker_turns"]),(3,1,1))
        descriptor=project(m,m["shared_origin"])
        self.assertIsNotNone(descriptor)
        self.assertEqual(descriptor["changed_paths"],["a.py"])
        self.assertIsNone(descriptor["test_observation_sha256"])
        self.assertNotIn(self.raw.decode(),json.dumps(m["completion"]))
        restarted=MissionStore(self.store.journal,clock=self.store.clock)
        self.assertEqual(restarted.latest(self.policy)["completion"],m["completion"])
        self.assertIsNone(restarted.claim_completion(self.policy,idle=True,mode="automatic",remote_projects=self.projects))

    def test_mismatched_head_blocks_completion_without_record(self):
        req=self.claim()
        result=self.store.finish_completion(req,self.policy,idle=True,head="9"*40,
            observed_at=int(self.store.clock()),remote_projects=self.projects)
        self.assertEqual(result,dict(state="blocked",reason="remote_head_mismatch"))
        m=self.store.latest(self.policy)
        self.assertEqual(m["status"],"active")
        self.assertNotIn("completion",m)
        self.assertIsNone(self.store.claim_completion(self.policy,idle=True,mode="automatic",remote_projects=self.projects))

    def test_interrupted_completion_never_replays(self):
        req=self.claim()
        restarted=MissionStore(self.store.journal,clock=self.store.clock)
        restarted.recover_completion()
        self.assertFalse(restarted.completion_claim_live(req,self.policy,idle=True,remote_projects=self.projects))
        self.assertIsNone(restarted.finish_completion(req,self.policy,idle=True,head=self.head,
            observed_at=int(self.store.clock()),remote_projects=self.projects))
        m=restarted.latest(self.policy)
        self.assertEqual(m["completion_attempt"]["state"],"interrupted")
        self.assertEqual(m["status"],"active")
        self.assertNotIn("completion",m)
