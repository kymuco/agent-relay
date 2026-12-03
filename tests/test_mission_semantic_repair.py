"""Semantic repair tests: real SQLite reservations with synthetic evidence projections."""
import copy
import json
import unittest
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

from mission_semantic_repair import POLICY, proposal, transition
from mission_goal_evaluation import build_contract
from mission_autonomous import _verified_history, native_admissions_valid
from mission_state import MissionStore
import test_mission_auto_evidence as fixture
from test_mission_autonomous_loop import FINISH


class SemanticRepairTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.AutoEvidenceTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store=self.f.store
        self.policy=replace(self.f.policy,semantic_repair_enabled=True)
        self.f.policy=self.policy
        self.f.f.policy=self.policy
        self.facts=self.f.f.facts
        self.f.prepare()
        m=self.store.latest(self.policy)
        # Test fixture only: emulate an original opt-in grant.
        with closing(self.store.journal._connect()) as db,db:
            raw=db.execute("SELECT grant_body FROM missions WHERE mission_id=?",(m["mission_id"],)).fetchone()[0]
            grant=json.loads(raw)
            grant["semantic_repair_policy"]=dict(POLICY)
            db.execute("UPDATE missions SET grant_body=? WHERE mission_id=?",(json.dumps(grant),m["mission_id"]))
        self.f.source_done()
        self.f.scope_done()

    def assess(self,status="partial",evidence="F01"):
        m=self.store.claim_goal_evaluation(self.policy)
        self.assertIsNotNone(m)
        c=build_contract(m)
        payload=dict(schema_version=1,manifest_sha256=c["manifest_sha256"],contract_sha256=c["contract_sha256"],
            criteria=[dict(criterion_id=x["criterion_id"],status=status,reason="Boundary defect in source",
                           evidence_ids=[] if status=="unknown" else [evidence]) for x in c["criteria"]])
        self.assertTrue(self.store.finish_goal_evaluation(m["mission_id"],m["goal_evaluation"]["request"],
            self.policy,text=json.dumps(payload)))
        return self.store.latest(self.policy)

    def test_observed_defect_reserves_once_and_archives(self):
        before=self.assess()
        spec=proposal(before,self.policy,self.f.now)
        self.assertIsNotNone(spec)
        self.assertEqual(spec["parent_sha"],before["integration"]["head_sha"])
        self.assertEqual(spec["paths"],["engine.py"])
        self.assertIsNone(proposal(before,replace(self.policy,semantic_repair_enabled=False),self.f.now))
        self.assertIsNone(proposal(before,self.policy,before["expires_at"]))
        self.assertIsNone(proposal({**before,"used_tasks":before["max_tasks"]},self.policy,self.f.now))
        m=self.store.reserve_native_task(self.policy,self.facts)
        self.assertIsNotNone(m)
        self.assertEqual(m["used_decisions"],before["used_decisions"])
        self.assertEqual(m["used_tasks"],before["used_tasks"]+1)
        self.assertEqual(m["used_worker_turns"],before["used_worker_turns"]+1)
        self.assertEqual(m["task_ledger"][:-1],before["task_ledger"])
        self.assertEqual(m["integration"],before["integration"])
        self.assertFalse(m.get("goal_evaluation"))
        self.assertFalse(m.get("source_evidence"))
        self.assertFalse(m.get("scope_evidence"))
        self.assertTrue(transition(m,m["task_ledger"][-2],m["task_ledger"][-1]))
        self.assertIsNone(self.store.reserve_native_task(self.policy,self.facts))
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
        with closing(self.store.journal._connect()) as db:
            row=db.execute("SELECT body FROM mission_semantic_repair WHERE mission_id=?",(m["mission_id"],)).fetchone()
            archive=json.loads(row[0])
            self.assertEqual(archive["previous_assessment"],before["goal_evaluation"])
            self.assertTrue(archive["rows"]["mission_source_evidence"])
            self.assertTrue(archive["rows"]["mission_scope_evidence"])
        restarted=MissionStore(self.store.journal,clock=self.store.clock)
        restarted.recover_native_tasks()
        self.assertEqual(restarted.latest(self.policy)["semantic_repair"],m["semantic_repair"])
        self.assertIsNone(restarted.reserve_native_task(self.policy,self.facts))

    def test_unknown_and_non_source_findings_do_not_authorize(self):
        m=self.assess(status="unknown")
        self.assertIsNone(proposal(m,self.policy,self.f.now))
        self.assertIsNone(self.store.reserve_native_task(self.policy,self.facts))

    def test_repair_continuation_requires_exact_archived_admission(self):
        before=self.assess()
        # Reuse the fixture's real dispatch/result/lineage binder.
        self.f.f.complete_native("3"*40,"4"*40)
        after=self.f.f.review(FINISH)
        self.assertEqual(after["integration"]["head_sha"],"3"*40)
        self.assertEqual(after["task_ledger"][:-1],before["task_ledger"])
        self.assertEqual(after["used_decisions"],before["used_decisions"]+1)
        ledger=_verified_history(after)
        self.assertIsNotNone(ledger)
        self.assertTrue(native_admissions_valid(after,ledger))
        self.assertFalse(after.get("goal_evaluation"))
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
        self.assertIsNone(self.store.reserve_native_task(self.policy,self.facts))
        bad=copy.deepcopy(after)
        bad["semantic_repair"]["admission_sha256"]="0"*64
        self.assertIsNone(_verified_history(bad))

    def test_satisfied_assessment_never_reopens_work(self):
        m=self.assess(status="satisfied")
        self.assertIsNone(proposal(m,self.policy,self.f.now))
        self.assertIsNone(self.store.reserve_native_task(self.policy,self.facts))
