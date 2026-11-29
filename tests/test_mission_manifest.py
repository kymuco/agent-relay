import copy
import json
import unittest
from mission_manifest import build_manifest, compact_manifest, manifest_status
from mission_continuation import digest
from mission_regression import compare_trees
from mission_cognition import accumulated_review_prompt
import test_mission_autonomous_loop as fixture
from test_mission_regression import BEFORE, AFTER


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.AutonomousLoopTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.second_reviewed()
        self.f.complete_native("1"*40,"2"*40)
        self.m=self.f.review(fixture.FINISH)
        self.store,self.policy=self.f.store,self.f.policy

    def with_observations(self):
        # Three consecutive trees, with identical boundary digests.
        trees=[{},BEFORE,BEFORE,AFTER]
        for n in (3,2,1):
            cp=self.store.claim_regression(self.policy)
            self.assertEqual(cp["task_no"],n)
            self.assertTrue(self.store.finish_regression(cp,self.policy,
                observation=compare_trees(trees[n-1],trees[n])))
        cp=self.store.claim_snapshot(self.policy)
        obs=dict(head_state="matched_at_both_reads",head_before=cp["commit_sha"],
            head_after=cp["commit_sha"],comparison=compare_trees(trees[0],trees[-1]),required_artifacts=[])
        self.assertTrue(self.store.finish_snapshot(cp,self.policy,observation=obs))
        return self.store.latest(self.policy)

    def test_deterministic_projection_no_mutation_or_authority(self):
        m=self.with_observations()
        before=copy.deepcopy(m)
        result=build_manifest(m)
        self.assertEqual(result,build_manifest(self.store.latest(self.policy)))
        self.assertEqual(m,before)
        self.assertEqual(result["manifest_sha256"],digest({k:v for k,v in result.items() if k!="manifest_sha256"}))
        self.assertEqual(result["consistency"],"consistent")
        self.assertEqual(result["coverage"],"incomplete") # fixture has no test plan
        self.assertFalse(result["goal_evaluated"])
        self.assertFalse(result["execution_authorized"])
        self.assertEqual(len(result["tasks"]),3)
        self.assertIn(result["manifest_sha256"],manifest_status(m))
        self.assertIn('"evidence_manifest"',accumulated_review_prompt(m,"Ragna"))
        self.assertEqual(self.store.autonomous_preview(self.policy,self.f.facts)["reason"],"propose_finish")

    def test_missing_is_not_conflict(self):
        m=build_manifest(self.m)
        self.assertEqual(m["consistency"],"consistent")
        self.assertEqual(m["coverage"],"incomplete")
        self.assertIn("latest_snapshot_not_observed",[x["code"] for x in m["gaps"]])

    def test_regression_request_and_digest_mismatch(self):
        m=self.with_observations()
        r=m["regression_evidence"][0]
        r["request"]["commit_sha"]="f"*40
        r["observation"]["parent_leaf_count"]=500
        result=build_manifest(m)
        codes=[x["code"] for x in result["conflicts"]]
        self.assertIn("regression_checkpoint_mismatch",codes)
        self.assertIn("regression_observation_invalid",codes)
        self.assertEqual(result["consistency"],"conflict")

    def test_cross_layer_tree_mismatch_even_with_valid_digest(self):
        m=self.with_observations()
        r=m["project_snapshots"][-1]
        r["observation"]["comparison"]["commit_leaves_sha256"]="f"*64
        r["observation_sha256"]=digest(r["observation"])
        result=build_manifest(m)
        self.assertIn("snapshot_final_tree_digest_mismatch",[x["code"] for x in result["conflicts"]])

    def test_foreign_head_and_stale_snapshot(self):
        m=self.with_observations()
        r=m["project_snapshots"][-1]
        r["observation"]=dict(head_state="mismatch",head_before="f"*40,head_after=None,
            comparison=None,required_artifacts=[])
        r["observation_sha256"]=digest(r["observation"])
        self.assertIn("snapshot_remote_head_mismatch",[x["code"] for x in build_manifest(m)["conflicts"]])
        r["request"]["task_no"]=2
        result=build_manifest(m)
        self.assertIn("latest_snapshot_unavailable_or_stale",[x["code"] for x in result["gaps"]])

    def test_historical_failures_not_latest_gaps(self):
        m=self.with_observations()
        from verification_routing import admit_plan
        from mission_snapshot import candidate
        for n,(t,status) in enumerate(zip(m["task_ledger"],("passed","failed","passed")),1):
            r=t["result"]["result"]
            sha=r["commit_sha"]
            wid=f"bot-1-work-{n}-"+"a"*32
            stamp="2026-01-01T00:00:00+00:00"
            r["verification"]=admit_plan(dict(route="local",preset="unittest",reason="fixture"),sha,
                {"local_presets":["unittest"]})
            r["workspace"]=dict(status="prepared",commit_sha=sha,workspace_id=wid,reason="",observed_at=stamp)
            r["execution"]=dict(status=status,commit_sha=sha,workspace_id=wid,preset="unittest",
                exit_code=0 if status=="passed" else 1,tests_run=14,elapsed_ms=1,observed_at=stamp)
        # Synthetic records change the latest result digest: bind the fixture
        # snapshot to that exact new result, as a fresh observation would do.
        m["project_snapshots"][-1]["request"]=candidate(m)
        result=build_manifest(m)
        self.assertEqual([t["verification"]["local_status"] for t in result["tasks"]],
            ["passed","failed","passed"])
        self.assertEqual(result["consistency"],"consistent")
        self.assertEqual(result["coverage"],"observed")
        self.assertIn("latest_ci_unknown",result["limitations"])
        self.assertEqual(result["gaps"],[])
