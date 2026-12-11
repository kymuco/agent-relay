import unittest
import io
import json
from urllib.error import URLError
from unittest.mock import patch
from mission_snapshot import candidate, observe, compact_snapshot, snapshot_status
from mission_cognition import accumulated_review_prompt
from mission_state import MissionStore
import test_mission_autonomous_loop as fixture
from test_mission_regression import BEFORE, AFTER


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.AutonomousLoopTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.second_reviewed()
        self.f.complete_native("1"*40,"2"*40)
        self.m=self.f.review(fixture.FINISH)
        self.store,self.policy=self.f.store,self.f.policy
        self.cp=candidate(self.m)
        self.assertIsNotNone(self.cp)

    def observation(self,cp,heads):
        first=dict(sha=cp["base_sha"],tree=cp["base_tree"],parents=[])
        last=dict(sha=cp["commit_sha"],tree=cp["commit_tree"],parents=[cp["parent_sha"]])
        with patch("mission_snapshot.read_head",side_effect=heads), \
             patch("mission_snapshot.read_commit_identity",side_effect=[first,last]), \
             patch("mission_snapshot._tree_entries",side_effect=[BEFORE,AFTER]):
            return observe(cp,permitted=lambda:True)

    def test_exact_head_net_change_and_artifacts(self):
        cp={**self.cp,"required_artifacts":[
            dict(path="test_interval_feedback_demo.py",recorded_blob="b"*40),
            dict(path="interval_feedback_demo.py",recorded_blob="a"*40),
            dict(path="missing.py",recorded_blob=None)]}
        o,reason=self.observation(cp,[cp["commit_sha"]]*2)
        self.assertEqual(reason,"")
        self.assertEqual(o["head_state"],"matched_at_both_reads")
        self.assertEqual(o["comparison"]["groups"]["other"]["counts"]["modified"],1)
        self.assertEqual([a["state"] for a in o["required_artifacts"]],["matches","differs","missing"])

    def test_mismatched_head_never_reads_foreign_tree(self):
        with patch("mission_snapshot.read_head",return_value="f"*40), \
             patch("mission_snapshot._tree_entries") as trees:
            o,reason=observe(self.cp,permitted=lambda:True)
        self.assertEqual(o["head_state"],"mismatch")
        self.assertIsNone(o["comparison"])
        trees.assert_not_called()

    def test_head_race_and_unavailable(self):
        o,_=self.observation(self.cp,[self.cp["commit_sha"],"f"*40])
        self.assertEqual(o["head_state"],"changed_during_read")
        self.assertIsNone(o["comparison"])
        self.assertEqual(self.observation(self.cp,[None]),(None,"head_unavailable"))
        self.assertEqual(self.observation(self.cp,[self.cp["commit_sha"],None]),(None,"head_unavailable"))

    def test_durable_store_and_no_budget_debit(self):
        cp=self.store.claim_snapshot(self.policy)
        self.assertEqual(cp,self.cp)
        self.assertIsNone(self.store.claim_snapshot(self.policy))
        o,_=self.observation(cp,[cp["commit_sha"]]*2)
        self.assertTrue(self.store.finish_snapshot(cp,self.policy,observation=o))
        self.assertFalse(self.store.finish_snapshot(cp,self.policy,observation=o))
        m=self.store.latest(self.policy)
        for k in ("task_ledger","integration","used_tasks","used_decisions","used_worker_turns"):
            self.assertEqual(self.m[k],m[k])
        self.assertTrue(compact_snapshot(m)["matches_latest_ledger"])
        self.assertIn("matched_at_both_reads",snapshot_status(m))
        self.assertIn('"project_snapshot"',accumulated_review_prompt(m,"Ragna"))
        self.assertIsNone(self.store.claim_snapshot(self.policy))
        self.assertEqual(self.store.autonomous_preview(self.policy,self.f.facts)["reason"],"propose_finish")

    def test_interrupted_claim_not_replayed(self):
        cp=self.store.claim_snapshot(self.policy)
        self.store.recover_snapshot()
        self.assertEqual(compact_snapshot(self.store.latest(self.policy))["state"],"interrupted")
        self.assertFalse(self.store.finish_snapshot(cp,self.policy))
        self.assertIsNone(self.store.claim_snapshot(self.policy))

    def test_checkpoint_change_rejected(self):
        from dataclasses import replace
        cp=self.store.claim_snapshot(self.policy)
        o,_=self.observation(cp,[cp["commit_sha"]]*2)
        policy=replace(self.policy,generation=1)
        self.assertTrue(self.store.finish_snapshot(cp,policy,observation=o))
        s=compact_snapshot(self.store.latest(policy))
        self.assertEqual(s["state"],"discarded")
        self.assertIsNone(s["head_state"])

    def test_transient_tree_read_recovers_inside_original_claim(self):
        cp=self.store.claim_snapshot(self.policy)
        first=dict(sha=cp["base_sha"],tree=cp["base_tree"],parents=[])
        last=dict(sha=cp["commit_sha"],tree=cp["commit_tree"],parents=[cp["parent_sha"]])
        def response(sha,entries):
            return io.BytesIO(json.dumps(dict(sha=sha,truncated=False,
                                                tree=list(entries.values()))).encode())
        with patch("mission_snapshot.read_head",return_value=cp["commit_sha"]), \
             patch("mission_snapshot.read_commit_identity",side_effect=[first,last]), \
             patch("artifact_registry.build_opener") as opener, \
             patch("github_verification_read.time.sleep"):
            get=opener.return_value.open
            get.side_effect=[URLError("temporary"),response(cp["base_tree"],BEFORE),
                             response(cp["commit_tree"],AFTER)]
            o,reason=observe(cp,permitted=lambda:True)
            self.assertEqual(get.call_count,3)
            self.assertEqual(get.call_args_list[0].args[0].full_url,
                             get.call_args_list[1].args[0].full_url)
        self.assertEqual(reason,"")
        self.assertEqual(o["head_state"],"matched_at_both_reads")
        self.assertTrue(self.store.finish_snapshot(cp,self.policy,observation=o))
        m=self.store.latest(self.policy)
        for k in ("task_ledger","integration","used_tasks","used_decisions","used_worker_turns"):
            self.assertEqual(self.m[k],m[k])
        self.assertIsNone(self.store.claim_snapshot(self.policy))
