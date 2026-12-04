"""Semantic repair epoch integration using the existing projected-evidence fixture.

All grant/repair/assessment/worker reservations and archives are real SQLite
transitions. Checkpoint projections and external observations are fixtures;
no live code quality or full shared native completion is established.
"""
from contextlib import closing
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from mission_continuation import digest
from mission_goal_evaluation import build_contract
from mission_source_evidence import git_blob,text_record
from mission_scope_evidence import _observation
from mission_auto_evidence import readiness
from mission_regression import compare_trees
from mission_state import MissionStore
from test_mission_regression import BEFORE,AFTER
from test_mission_autonomous_loop import FINISH
import test_mission_semantic_repair as fixture


class RepairEpochSimulationTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.SemanticRepairTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store,self.policy=self.f.store,self.f.policy

    def test_v07_fresh_evidence_and_assessment_after_semantic_repair(self):
        before=self.f.assess()
        old=deepcopy(before["goal_evaluation"])
        old_source=deepcopy(before["source_evidence"])
        self.f.f.f.complete_native("3"*40,"4"*40)
        after=self.f.f.f.review(FINISH)
        self.assertEqual(after["integration"]["head_sha"],"3"*40)
        self.assertEqual(after["semantic_repair"]["evaluation_debits"],1)
        self.assertFalse(after.get("goal_evaluation"))
        self.assertFalse(after.get("source_evidence"))
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
        cp=self.store.claim_regression(self.policy)
        self.assertEqual(cp["task_no"],4)
        self.assertTrue(self.store.finish_regression(cp,self.policy,observation=compare_trees(BEFORE,AFTER)))
        cp=self.store.claim_snapshot(self.policy)
        self.assertEqual(cp["task_no"],4)
        self.assertTrue(self.store.finish_snapshot(cp,self.policy,reason="head_unavailable"))
        m=self.store.latest(self.policy)
        c=build_contract(m)
        raw=b"def add(a,b):\n    return a + b\n"
        blob=git_blob(raw)
        t=m["task_ledger"][-1]
        # These are new checkpoint projections for the new epoch, not reused
        # old observations. The existing fixture isolates projection logic.
        sc={**self.f.f.sc,"task_no":4,"work_id":t["work_id"],"event_id":t["event_id"],
            "commit_sha":"3"*40,"commit_tree":"4"*40,"parent_sha":t["base_sha"],
            "manifest_sha256":c["manifest_sha256"],"intent_sha256":c["intent_sha256"],
            "paths":[dict(path="engine.py",git_blob_sha=blob)]}
        qc=deepcopy(self.f.f.qc)
        qc.update(commit_sha=sc["commit_sha"],manifest_sha256=sc["manifest_sha256"],
                  intent_sha256=sc["intent_sha256"])
        qc["commits"][0].update(task_no=4,parent_sha=t["base_sha"],commit_sha=sc["commit_sha"])
        observation=dict(schema_version=1,request_sha256=digest(sc),commit_sha=sc["commit_sha"],
            total_bytes=len(raw),files=[text_record("engine.py",blob,raw)])
        def native_test(current):
            return {"status":"passed","commit_sha":sc["commit_sha"]} if current["integration"]["head_sha"]==sc["commit_sha"] else None
        with patch("mission_source_evidence.checkpoint",return_value=sc), \
             patch("mission_scope_evidence.checkpoint",return_value=qc), \
             patch("mission_auto_evidence.native_test",side_effect=native_test):
            self.assertEqual(readiness(self.store.latest(self.policy)),"source_not_ready")
            self.assertEqual(self.f.f.claim("source"),sc)
            self.assertFalse(self.store.finish_source_evidence(old_source[-1]["request"],self.policy,
                projects={"demo"},observation=old_source[-1]["observation"]))
            self.assertTrue(self.store.finish_source_evidence(sc,self.policy,projects={"demo"},observation=observation))
            req=self.f.f.claim("scope")
            self.assertIsNotNone(req)
            row=qc["commits"][0]
            o=_observation(req,[dict(task_no=4,parent_sha=row["parent_sha"],commit_sha=row["commit_sha"],
                comparison_sha256=row["comparison_sha256"],changes=[
                    dict(path="engine.py",before=None,after=["blob","100644",blob],change="added")])])
            self.assertTrue(self.store.finish_scope_evidence(req,self.policy,projects={"demo"},observation=o))
            self.assertEqual(readiness(self.store.latest(self.policy)),"ready")
            claimed=self.store.claim_goal_evaluation(self.policy)
            self.assertIsNotNone(claimed)
            new=claimed["goal_evaluation"]["request"]
            self.assertEqual(new["head_sha"],sc["commit_sha"])
            self.assertNotEqual(new["contract_sha256"],old["request"]["contract_sha256"])
            payload={k:old["evaluation"][k] for k in ("schema_version","manifest_sha256","contract_sha256","criteria")}
            # An earlier claim cannot finish the new epoch.
            self.assertFalse(self.store.finish_goal_evaluation(claimed["mission_id"],old["request"],self.policy,
                text=json.dumps(payload)))
            contract=build_contract(claimed)
            payload=dict(schema_version=1,manifest_sha256=contract["manifest_sha256"],
                contract_sha256=contract["contract_sha256"],criteria=[
                    dict(criterion_id=x["criterion_id"],status="satisfied",reason="Fixture assessment of new source",
                         evidence_ids=["F01"]) for x in contract["criteria"]])
            self.assertTrue(self.store.finish_goal_evaluation(claimed["mission_id"],new,self.policy,text=json.dumps(payload)))
            final=self.store.latest(self.policy)
            self.assertTrue(final["goal_evaluation"]["evaluation"]["all_satisfied"])
            # This field counts the current epoch only. The archived debit
            # is separate but remains charged to the original mission.
            self.assertEqual(final["goal_evaluation_used_decisions"],1)
            self.assertEqual(final["semantic_repair"]["evaluation_debits"],1)
            self.assertEqual(final["goal_evaluation_used_decisions"]+
                final["semantic_repair"]["evaluation_debits"],2)
            self.assertEqual(final["used_tasks"],before["used_tasks"]+1)
            self.assertEqual(final["used_worker_turns"],before["used_worker_turns"]+1)
            self.assertEqual(final["used_decisions"],before["used_decisions"]+2)
            self.assertEqual(final["expires_at"],before["expires_at"])
            self.assertIsNone(self.store.reserve_native_task(self.policy,self.f.facts))
            self.assertEqual(final["status"],"active")  # formal completion is a separate gate
            reopened=MissionStore(self.store.journal,clock=self.store.clock)
            self.assertEqual(reopened.latest(self.policy),final)
            with closing(self.store.journal._connect()) as db:
                archive=json.loads(db.execute("SELECT body FROM mission_semantic_repair").fetchone()[0])
            self.assertEqual(archive["previous_assessment"],old)
