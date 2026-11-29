import copy
import json
import unittest
from dataclasses import replace
from mission_completion import local_preview, observe_preview, completion_status
from mission_goal_evaluation import build_contract
from mission_snapshot import candidate
from mission_regression import compare_trees
from mission_manifest import build_manifest
from test_mission_regression import BEFORE, AFTER
import test_mission_autonomous_loop as fixture


class CompletionTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.AutonomousLoopTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.second_reviewed()
        self.f.complete_native("1"*40,"2"*40)
        self.m=self.f.review(fixture.FINISH)
        self.store,self.policy=self.f.store,self.f.policy
        trees=[{},BEFORE,BEFORE,AFTER]
        for n in (3,2,1):
            cp=self.store.claim_regression(self.policy)
            self.assertTrue(self.store.finish_regression(cp,self.policy,observation=compare_trees(trees[n-1],trees[n])))
        cp=self.store.claim_snapshot(self.policy)
        obs=dict(head_state="matched_at_both_reads",head_before=cp["commit_sha"],
            head_after=cp["commit_sha"],comparison=compare_trees(trees[0],trees[-1]),required_artifacts=[])
        self.assertTrue(self.store.finish_snapshot(cp,self.policy,observation=obs))
        self.m=self.store.latest(self.policy)
        # Synthetic admitted local observations, same fixture pattern as the
        # manifest continuity test. No actual test execution is claimed here.
        from verification_routing import admit_plan
        for n,t in enumerate(self.m["task_ledger"],1):
            r=t["result"]["result"]
            sha=r["commit_sha"]
            wid=f"bot-1-work-{n}-"+"a"*32
            stamp="2026-01-01T00:00:00+00:00"
            r["verification"]=admit_plan(dict(route="local",preset="unittest",reason="fixture"),sha,
                {"local_presets":["unittest"]})
            r["workspace"]=dict(status="prepared",commit_sha=sha,workspace_id=wid,reason="",observed_at=stamp)
            r["execution"]=dict(status="passed",commit_sha=sha,workspace_id=wid,preset="unittest",
                exit_code=0,tests_run=14,elapsed_ms=1,observed_at=stamp)
        # Admissions bind earlier task histories; update the synthetic fixture
        # only through a test seam for that already-tested historical gate.
        self.m["project_snapshots"][-1]["request"]=candidate(self.m)
        self.now=self.m["created_at"]+1
        self.m["used_decisions"]+=1
        self.m["goal_evaluation_used_decisions"]=1
        from mission_goal_state import goal_candidate
        from mission_goal_evaluation import parse_evaluation
        from unittest.mock import patch
        patcher=patch("mission_goal_state.native_admissions_valid",return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        cp=goal_candidate(self.m,self.policy,claimed=True)
        self.assertIsNotNone(cp)
        c=build_contract(self.m)
        response=dict(schema_version=1,manifest_sha256=c["manifest_sha256"],contract_sha256=c["contract_sha256"],
            criteria=[dict(criterion_id=x["criterion_id"],status="satisfied",reason="Fixture only",
                           evidence_ids=["T03.lineage"]) for x in c["criteria"]])
        self.m["goal_evaluation"]=dict(request=cp,state="observed",claimed_at=self.now,
            ended_at=self.now,evaluation=parse_evaluation(json.dumps(response),self.m))
        self.assertEqual(build_manifest(self.m)["coverage"],"observed")

    def preview(self,m=None,**kw):
        return local_preview(self.m if m is None else m,self.policy,
            owner_user_id=kw.get("owner",self.m["owner_user_id"]),idle=kw.get("idle",True),now=kw.get("now",self.now))

    def test_matching_head_technical_only(self):
        initial=self.preview()
        self.assertTrue(initial["local_ready"])
        before=copy.deepcopy(self.m)
        r=observe_preview(initial,current=self.preview,permitted=lambda:True,clock=lambda:self.now,
            reader=lambda *a,**k:initial["identity"]["head_sha"])
        self.assertTrue(r["technical_ready"])
        self.assertEqual(r["outcome"],"blocked")
        self.assertEqual(r["reason"],"formal_finish_not_authorized")
        self.assertFalse(r["formal_finish_authorized"])
        self.assertFalse(r["execution_authorized"])
        self.assertEqual(before,self.m)
        self.assertIn("Technical readiness: ready",completion_status(r))

    def test_remote_mismatch_and_unknown(self):
        for head,reason in (("f"*40,"remote_head_mismatch"),(None,"remote_head_unavailable")):
            r=observe_preview(self.preview(),current=self.preview,permitted=lambda:True,
                clock=lambda:self.now,reader=lambda *a,**k:head)
            self.assertFalse(r["technical_ready"])
            self.assertEqual(r["reason"],reason)

    def test_checkpoint_change_after_read(self):
        initial=self.preview()
        r=observe_preview(initial,current=lambda:self.preview(idle=False),permitted=lambda:True,
            clock=lambda:self.now,reader=lambda *a,**k:initial["identity"]["head_sha"])
        self.assertEqual(r["reason"],"grant_or_checkpoint_changed")
        self.assertIsNone(r["observed_head"])

    def test_no_remote_on_local_block(self):
        from unittest.mock import Mock
        reader=Mock()
        for initial in (self.preview(owner=-1),self.preview(idle=False),
                        self.preview(now=self.m["expires_at"])):
            self.assertFalse(initial["local_ready"])
            observe_preview(initial,current=self.preview,permitted=lambda:True,
                            clock=lambda:self.now,reader=reader)
        reader.assert_not_called()

    def test_forged_counts_or_stale_evaluation(self):
        m=copy.deepcopy(self.m)
        m["goal_evaluation"]["evaluation"]["counts"]["satisfied"]=99
        self.assertEqual(self.preview(m)["checks"]["evaluation_schema_and_digest"],"blocked")
        m=copy.deepcopy(self.m)
        m["goal_evaluation"]["request"]["contract_sha256"]="f"*64
        self.assertEqual(self.preview(m)["checks"]["evaluation_identity"],"blocked")

    def test_unknown_criterion_never_technically_ready(self):
        from mission_goal_evaluation import parse_evaluation
        m=copy.deepcopy(self.m)
        r=m["goal_evaluation"]["evaluation"]
        payload={k:copy.deepcopy(r[k]) for k in ("schema_version","manifest_sha256","contract_sha256","criteria")}
        payload["criteria"][0]["status"]="unknown"
        m["goal_evaluation"]["evaluation"]=parse_evaluation(json.dumps(payload),m)
        p=self.preview(m)
        self.assertEqual(p["checks"]["evaluation_schema_and_digest"],"pass")
        self.assertEqual(p["checks"]["all_criteria_satisfied"],"blocked")
