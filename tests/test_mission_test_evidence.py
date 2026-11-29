import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from dataclasses import replace

from local_execution import run_local_tests, execution_record
from test_execution_evidence import normalize_rows, from_output
from mission_test_evidence import normalize,status,checkpoint,current_bundle
from mission_continuation import digest
from mission_goal_evaluation import build_contract
from mission_state import MissionStore
import test_mission_goal_state as fixture

STAMP="2026-11-29T12:00:00+00:00"
SHA="a"*40
WORKSPACE=dict(status="prepared",commit_sha=SHA,workspace_id="bot-5-work-1-"+"b"*32,
    reason="",observed_at=STAMP)


class StructuredRunnerTests(unittest.TestCase):
    def run_fixture(self,source):
        with tempfile.TemporaryDirectory() as d:
            directory=Path(d).resolve()
            (directory/"test_example.py").write_text(source,encoding="utf-8")
            with patch("local_execution.verify_prepared_workspace",return_value=directory), \
                 patch.dict(os.environ,{"WORK_PYTHON":""}):
                return run_local_tests(directory,directory,"example/sandbox",SHA,WORKSPACE,
                    "unittest",timeout=10,permitted=lambda:True,structured=True)

    def test_real_callbacks_pass_fail_error_skip_expected_unexpected(self):
        source="""import unittest
class Tests(unittest.TestCase):
    def test_ok(self): self.assertEqual(1,1)
    def test_fail(self): self.fail('failure')
    def test_error(self): raise RuntimeError('error')
    @unittest.skip('skip')
    def test_skip(self): pass
    @unittest.expectedFailure
    def test_expected(self): self.fail('expected')
    @unittest.expectedFailure
    def test_unexpected(self): pass
"""
        e=self.run_fixture(source)
        self.assertEqual((e["status"],e["tests_run"],e["exit_code"]),("failed",6,1))
        self.assertEqual(e["test_details"]["counts"],dict(passed=1,failed=1,error=1,
            skipped=1,expected_failure=1,unexpected_success=1))
        self.assertEqual(execution_record(e,WORKSPACE,SHA),e)

    def test_real_subtests_and_setup_error(self):
        e=self.run_fixture("""import unittest
class Tests(unittest.TestCase):
    def test_sub(self):
        for i in range(3):
            with self.subTest(i=i): self.assertEqual(i,0)
    def test_ok(self): pass
""")
        self.assertEqual(e["tests_run"],2)
        self.assertEqual(e["test_details"]["counts"]["failed"],1)
        self.assertEqual(e["test_details"]["counts"]["passed"],1)
        e=self.run_fixture("""import unittest
class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): raise RuntimeError('setup')
    def test_ok(self): pass
""")
        self.assertNotEqual(e["status"],"passed")
        self.assertNotIn("test_details",e)

    def test_details_reject_duplicate_mismatch_and_tampering(self):
        e=self.run_fixture("import unittest\nclass Tests(unittest.TestCase):\n    def test_ok(self): pass\n")
        d=e["test_details"]
        core={k:v for k,v in e.items() if k!="test_details"}
        self.assertIsNone(normalize_rows(d["tests"]*2,{**core,"tests_run":2}))
        self.assertIsNone(normalize_rows([dict(test_id="Tests.test_ok",outcome="failed")],core))
        self.assertIsNone(from_output(b"AGENTRELAY_TEST_DETAILS:[]\nAGENTRELAY_TEST_DETAILS:[]\n",core))
        bad=copy.deepcopy(e)
        bad["test_details"]["tests"][0]["test_id"]="other.test_ok"
        self.assertNotIn("test_details",execution_record(bad,WORKSPACE,SHA))


class MissionTestEvidenceTests(unittest.TestCase):
    setUp=fixture.GoalStateTests.setUp
    arm=fixture.GoalStateTests.arm
    response=fixture.GoalStateTests.response

    def cp(self):
        m=self.store.latest(self.policy)
        t=m["task_ledger"][-1]
        return dict(schema_version=1,mission_id=m["mission_id"],generation=m["generation"],
            project=m["project"],repository=m["repository"],branch=t["branch"],task_no=3,
            work_id=t["work_id"],event_id=t["event_id"],commit_sha=t["result"]["commit_sha"],
            commit_tree="2"*40,parent_sha=t["base_sha"],manifest_sha256=build_contract(m)["manifest_sha256"],
            source_bundle_sha256="a"*64,preset="unittest",original_execution_sha256="b"*64)

    def observation(self,cp,failed=False):
        sha=cp["commit_sha"]
        w={**WORKSPACE,"commit_sha":sha}
        e=dict(status="failed" if failed else "passed",commit_sha=sha,workspace_id=w["workspace_id"],
            preset="unittest",exit_code=1 if failed else 0,tests_run=1,elapsed_ms=12,observed_at=STAMP)
        e["test_details"]=normalize_rows([dict(test_id="test_example.Tests.test_ok",
            outcome="failed" if failed else "passed")],e)
        return dict(request_sha256=digest(cp),workspace=w,execution=e,
            remote_head_before=sha,remote_head_after=sha)

    def claim(self,message=98850,owner=None,projects=None):
        return self.store.claim_test_evidence(self.m["mission_id"],message_id=message,
            owner_user_id=self.m["owner_user_id"] if owner is None else owner,policy=self.policy,
            projects={"demo"} if projects is None else projects)

    def test_real_checkpoint_uses_source_bundle_not_test_bundle(self):
        cp=self.cp()
        m=self.store.latest(self.policy)
        source_cp={k:v for k,v in cp.items() if k not in
            ("project","source_bundle_sha256","preset","original_execution_sha256")}
        source={"observation_sha256":cp["source_bundle_sha256"]}
        o={"commit_sha":cp["commit_sha"],"plan":{"admission":"admitted",
            "route":"local","preset":"unittest"},
            "local":{"preset":"unittest","status":"passed","tests_run":87}}
        expected={**cp,"original_execution_sha256":digest(o["local"])}
        with patch("mission_test_evidence.source_checkpoint",return_value=source_cp), \
             patch("mission_test_evidence.current_source_bundle",return_value=source), \
             patch("mission_test_evidence.verification_history",return_value=[{"observations":[o]}]), \
             patch("mission_test_evidence.source_candidate",return_value=source_cp):
            self.assertEqual(checkpoint(m),expected)
            self.assertIsNone(current_bundle(m))
            self.assertEqual(self.claim(),expected)
            self.assertTrue(self.store.finish_test_evidence(expected,self.policy,projects={"demo"},
                observation=self.observation(expected)))
            after=self.store.latest(self.policy)
            self.assertEqual(checkpoint(after),expected)
            self.assertIsNotNone(current_bundle(after))
            self.assertIn("Checkpoint: matches",status(after))
            self.assertIsNone(self.claim(message=98851))

    def test_claim_denial_explains_expiry_scope_and_owner(self):
        m=self.store.latest(self.policy)
        def claim(owner,projects):
            denial=[]
            result=self.store.claim_test_evidence(m["mission_id"],owner_user_id=owner,
                message_id=98899,policy=self.policy,projects=projects,denial=denial)
            self.assertIsNone(result)
            self.assertEqual(len(denial),1)
            return denial[0]
        self.assertEqual(claim(-1,{"demo"}),"owner_mismatch")
        self.assertEqual(claim(m["owner_user_id"],set()),"local_unittest_project_not_enabled")
        self.store.clock=lambda:m["expires_at"]
        self.assertEqual(claim(m["owner_user_id"],{"demo"}),"mission_expired_deadline_reached")
        self.assertEqual(self.store.latest(self.policy)["status"],"expired")
        self.assertFalse(self.store.latest(self.policy).get("test_evidence"))

    def test_checkpoint_diagnoses_missing_source_and_wrong_sha(self):
        m=self.store.latest(self.policy)
        cp=self.cp()
        with patch("mission_test_evidence.source_checkpoint",return_value=cp), \
             patch("mission_test_evidence.current_source_bundle",return_value=None):
            self.assertIsNone(checkpoint(m))
            self.assertIn("source_bundle_unavailable_or_stale",status(m))
        with patch("mission_test_evidence.source_checkpoint",return_value=cp), \
             patch("mission_test_evidence.current_source_bundle",return_value={"observation_sha256":"a"*64}), \
             patch("mission_test_evidence.verification_history",return_value=[{"observations":[
                 {"commit_sha":"f"*40,"plan":None,"local":None}]}]):
            self.assertIsNone(checkpoint(m))
            self.assertIn("verification_sha_mismatch",status(m))

    def test_rerun_history_is_distinct_and_enriches_contract(self):
        self.assertTrue(self.arm())
        m=self.store.claim_goal_evaluation(self.policy)
        self.assertTrue(self.store.finish_goal_evaluation(m["mission_id"],m["goal_evaluation"]["request"],
            self.policy,text=self.response(m)))
        old=self.store.latest(self.policy)
        cp=self.cp()
        with patch("mission_test_evidence.source_candidate",return_value={"fixture":True}), \
             patch("mission_test_evidence.checkpoint",return_value=cp):
            self.assertIsNone(self.claim(projects=set()))
            self.assertEqual(self.claim(),cp)
            self.assertIsNone(self.claim(message=98851))
            self.assertTrue(self.store.finish_test_evidence(cp,self.policy,projects={"demo"},observation=self.observation(cp)))
            m=self.store.latest(self.policy)
            self.assertEqual(m["task_ledger"],old["task_ledger"])
            self.assertEqual(m["goal_evaluation"],old["goal_evaluation"])
            self.assertEqual(m["used_decisions"],old["used_decisions"])
            self.assertEqual(m["used_worker_turns"],old["used_worker_turns"])
            c=build_contract(m)
            self.assertEqual(c["manifest_sha256"],build_contract(old)["manifest_sha256"])
            self.assertNotEqual(c["contract_sha256"],build_contract(old)["contract_sha256"])
            self.assertEqual(next(x for x in c["evidence"] if x["evidence_id"]=="V01")["facts"]["execution"]["tests_run"],1)
            self.assertIn("passed · test_example.Tests.test_ok",status(m))
            reopened=MissionStore(self.store.journal,clock=self.store.clock)
            self.assertEqual(reopened.latest(self.policy)["test_evidence"],m["test_evidence"])

    def test_failed_rerun_preserved_and_mismatched_head_rejected(self):
        cp=self.cp()
        o=self.observation(cp,failed=True)
        self.assertEqual(normalize(cp,o),o)
        self.assertIsNone(normalize(cp,{**o,"remote_head_after":"f"*40}))
        with patch("mission_test_evidence.source_candidate",return_value={"fixture":True}), \
             patch("mission_test_evidence.checkpoint",return_value=cp):
            self.assertEqual(self.claim(),cp)
            self.assertTrue(self.store.finish_test_evidence(cp,self.policy,projects={"demo"},observation=o))
            self.assertEqual(self.store.latest(self.policy)["test_evidence"][0]["observation"]["execution"]["status"],"failed")

    def test_interrupted_attempt_never_replayed(self):
        cp=self.cp()
        with patch("mission_test_evidence.source_candidate",return_value={"fixture":True}), \
             patch("mission_test_evidence.checkpoint",return_value=cp):
            self.assertEqual(self.claim(),cp)
            self.store.recover_test_evidence()
            self.assertEqual(self.store.latest(self.policy)["test_evidence"][0]["state"],"interrupted")
            self.assertIsNone(self.claim(message=98851))
            self.assertFalse(self.store.finish_test_evidence(cp,self.policy,projects={"demo"},observation=self.observation(cp)))
