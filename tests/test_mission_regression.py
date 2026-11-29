"""Exact-SHA observational regression evidence; no execution or budget debit."""
import copy
import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from agent_relay import AgentRelay
from mission_cognition import accumulated_review_prompt
from mission_regression import (compare_trees, observe, candidates, regression_status,
                                MAX_ENTRIES, MAX_SAMPLES)
from mission_state import MissionStore
import test_mission_autonomous_loop as fixture


def entry(path,sha="a"*40,mode="100644",kind="blob"):
    return dict(path=path,sha=sha,mode=mode,type=kind)


def tree(*items):
    return {e["path"]:e for e in items}


BEFORE=tree(entry("interval_feedback_demo.py"),
            entry("test_interval_feedback_demo.py","b"*40),
            entry(".github/workflows/ci.yml","c"*40))
AFTER=tree(entry("interval_feedback_demo.py","d"*40),
           entry("test_interval_feedback_demo.py","b"*40),
           entry(".github/workflows/ci.yml","c"*40))


class RegressionComparisonTests(unittest.TestCase):
    def test_identical_tests_and_one_source_change(self):
        r=compare_trees(BEFORE,AFTER)
        self.assertEqual(r["groups"]["tests"]["counts"],dict(added=0,modified=0,removed=0,unchanged=1))
        self.assertEqual(r["groups"]["other"]["counts"]["modified"],1)
        self.assertEqual(r["groups"]["verification_config"]["counts"]["unchanged"],1)
        test=r["groups"]["tests"]["samples"][0]
        self.assertEqual(test["before"],test["after"])
        self.assertEqual(test["before"][2],"b"*40)
        self.assertNotEqual(r["parent_leaves_sha256"],r["commit_leaves_sha256"])
        self.assertEqual(r,compare_trees(dict(reversed(list(BEFORE.items()))),AFTER))

    def test_add_delete_config_mode_and_symlink_changes(self):
        a=tree(entry("tests/old.py"),entry("test_mode.py"),entry("pyproject.toml"),
               entry("tests","a"*40,"040000","tree"),entry("submodule","b"*40,"160000","commit"))
        b=tree(entry("tests/new.py"),entry("test_mode.py",mode="100755"),
               entry("pyproject.toml","e"*40),entry("tests","c"*40,"040000","tree"),
               entry("submodule","d"*40,"160000","commit"),entry("link","f"*40,"120000"))
        r=compare_trees(a,b)
        self.assertEqual(r["groups"]["tests"]["counts"],dict(added=1,modified=1,removed=1,unchanged=0))
        self.assertEqual(r["groups"]["verification_config"]["counts"]["modified"],1)
        self.assertEqual(r["groups"]["other"]["counts"]["modified"],1)
        self.assertEqual((r["parent_leaf_count"],r["commit_leaf_count"]),(4,5))

    def test_invalid_tree_and_bounded_samples(self):
        for bad in (None,{"x":entry("y")},tree(entry("x","not-a-sha")),tree(entry("x",mode="123"))):
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                compare_trees(bad,{})
        with self.assertRaises(ValueError):
            compare_trees({str(i):entry(str(i)) for i in range(MAX_ENTRIES+1)}, {})
        a=tree(*(entry(f"tests/test_{i}.py") for i in range(20)),entry(".env.secret"))
        r=compare_trees({},a)
        self.assertEqual(r["groups"]["tests"]["counts"]["added"],20)
        self.assertEqual(len(r["groups"]["tests"]["samples"]),MAX_SAMPLES)
        self.assertEqual(r["groups"]["other"]["counts"]["added"],1)
        self.assertNotIn(".env.secret",json.dumps(r))

    def test_remote_identity_mismatch_and_unknown_tree(self):
        cp=dict(repository="owner/repo",parent_sha="a"*40,parent_tree="b"*40,
                commit_sha="c"*40,commit_tree="d"*40)
        parent=dict(sha=cp["parent_sha"],tree=cp["parent_tree"],parents=[])
        child=dict(sha=cp["commit_sha"],tree=cp["commit_tree"],parents=[cp["parent_sha"]])
        with patch("mission_regression.read_commit_identity",side_effect=[parent,dict(child,parents=[])]), \
             patch("mission_regression._tree_entries") as read:
            self.assertEqual(observe(cp,permitted=lambda:True),(None,"commit_identity_mismatch"))
            read.assert_not_called()
        with patch("mission_regression.read_commit_identity",side_effect=[parent,child]), \
             patch("mission_regression._tree_entries",side_effect=[BEFORE,None]):
            self.assertEqual(observe(cp,permitted=lambda:True),(None,"tree_unavailable"))
        with patch("mission_regression.read_commit_identity",side_effect=[parent,child]), \
             patch("mission_regression._tree_entries",side_effect=[BEFORE,AFTER]):
            self.assertEqual(observe(cp,permitted=lambda:True),(compare_trees(BEFORE,AFTER),""))


class RegressionStoreTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.AutonomousLoopTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store,self.policy=self.f.store,self.f.policy

    def completed(self):
        self.f.second_reviewed()
        self.f.complete_native("1"*40,"2"*40)
        return self.f.review(fixture.FINISH)

    def test_backfill_stopped_mission_no_ledger_changes_or_budget(self):
        before=self.completed()
        self.assertEqual([c["task_no"] for c in candidates(before)],[1,2,3])
        for n in (3,2,1):
            cp=self.store.claim_regression(self.policy)
            self.assertEqual(cp["task_no"],n)
            self.assertIsNone(self.store.claim_regression(self.policy))
            self.assertTrue(self.store.finish_regression(cp,self.policy,observation=compare_trees(BEFORE,AFTER)))
            self.assertFalse(self.store.finish_regression(cp,self.policy,observation=compare_trees(BEFORE,AFTER)))
        after=self.store.latest(self.policy)
        self.assertEqual(after["task_ledger"],before["task_ledger"])
        self.assertEqual(after["integration"],before["integration"])
        for k in ("used_tasks","used_decisions","used_worker_turns"):
            self.assertEqual(after[k],before[k])
        self.assertIsNone(self.store.claim_regression(self.policy))
        self.assertEqual(self.store.autonomous_preview(self.policy,self.f.facts)["reason"],"propose_finish")
        self.assertIn("identical Git object: "+"b"*40,regression_status(after,3))
        prompt=accumulated_review_prompt(after,"Ragna")
        self.assertIn('"regression_evidence"',prompt)
        self.assertIn('"path_heuristic_v1"',json.dumps(after))
        self.assertNotIn("interval_feedback_demo.py",json.loads(prompt.split("Context JSON:\n",1)[1])["regression_evidence"].__str__())

    def test_restart_and_generation_fence(self):
        self.completed()
        cp=self.store.claim_regression(self.policy)
        restarted=MissionStore(self.f.f.f.f.journal,clock=lambda:self.f.f.f.f.now)
        restarted.recover_regression()
        self.assertEqual(restarted.latest(self.policy)["regression_evidence"][-1]["state"],"interrupted")
        self.assertFalse(restarted.finish_regression(cp,self.policy,observation=compare_trees(BEFORE,AFTER)))
        cp2=restarted.claim_regression(self.policy)
        self.assertEqual(cp2["task_no"],2)
        p=replace(self.policy,generation=1)
        self.assertTrue(restarted.finish_regression(cp2,p,observation=compare_trees(BEFORE,AFTER)))
        rows=restarted.latest(p)["regression_evidence"]
        self.assertEqual(rows[0]["state"],"discarded")
        self.assertIsNone(rows[0]["observation"])
        self.assertIsNone(restarted.claim_regression(p))

    def test_host_observation_without_model_or_worker(self):
        self.completed()
        h=self.f.f.f.host()
        h._run_regression.side_effect=lambda *a:AgentRelay._run_regression(h,*a)
        with patch("agent_relay.observe_regression",return_value=(compare_trees(BEFORE,AFTER),"")) as read:
            AgentRelay._tick_regression(h)
        read.assert_called_once()
        h._background.run.assert_not_called()
        h.mission_cognition.turn.assert_not_called()
        self.assertFalse(h._native_worker_lock.locked())
        self.assertEqual(self.store.latest(self.policy)["regression_evidence"][-1]["state"],"observed")

    def test_unavailable_stays_unknown(self):
        self.completed()
        cp=self.store.claim_regression(self.policy)
        self.assertTrue(self.store.finish_regression(cp,self.policy,reason="tree_unavailable"))
        row=self.store.latest(self.policy)["regression_evidence"][-1]
        self.assertEqual(row["state"],"unavailable")
        self.assertIsNone(row["observation"])
        self.assertEqual(self.store.claim_regression(self.policy)["task_no"],2)
