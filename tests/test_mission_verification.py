import copy
import json
import unittest
from mission_verification import verification_history, compact_verification, verification_status
from mission_cognition import accumulated_review_prompt
import test_mission_autonomous_loop as fixture


class VerificationHistoryTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.AutonomousLoopTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.second_reviewed()
        self.f.complete_native("1"*40,"2"*40)
        self.m=self.f.review(fixture.FINISH)

    def test_durable_projection_and_no_budget_changes(self):
        before=copy.deepcopy(self.m)
        rows=verification_history(self.m)
        self.assertEqual([r["task_no"] for r in rows],[1,2,3])
        self.assertFalse(rows[0]["latest_task"])
        self.assertTrue(rows[-1]["latest_task"])
        self.assertTrue(rows[-1]["matches_recorded_head"])
        self.assertIsNone(rows[-1]["observations"][-1]["local"])
        self.assertEqual(self.m,before)
        self.assertEqual(rows,verification_history(self.f.store.latest(self.f.policy)))
        self.assertIn("Verification Continuity",verification_status(self.m,3))
        self.assertIn('"verification_continuity"',accumulated_review_prompt(self.m,"Ragna"))

    def test_different_sha_and_missing_are_unknown(self):
        t=self.m["task_ledger"][-1]
        t["result"]["result"]["commit_sha"]="f"*40
        row=verification_history(self.m)[-1]
        self.assertEqual(row["observations"][-1]["state"],"unknown")
        self.assertFalse(row["matches_recorded_head"])
        self.assertEqual(compact_verification(self.m)[-1]["observations"][-1]["local_status"],"unknown")

    def test_recovery_preserves_original_and_does_not_promote_failed_attempt(self):
        t=self.m["task_ledger"][-1]
        original=copy.deepcopy(t["result"])
        original["remote_verified"]=False
        t["result"]["recovery"]={"original_terminal":original}
        self.m["verification_recoveries"]=[dict(task_no=3,recovery_id="r",state="failed",
            request={"commit_sha":"1"*40},evidence={"untrusted":"test passed"},reason="local_not_passed")]
        row=verification_history(self.m)[-1]
        self.assertEqual([o["provenance"] for o in row["observations"]],
                         ["original_terminal","verification_recovery"])
        self.assertEqual(row["observations"][0]["state"],"unknown")
        self.assertEqual(row["recovery_attempts"][0]["state"],"failed")
        self.assertIsNone(row["observations"][-1]["local"])
        self.assertNotIn("test passed",json.dumps(compact_verification(self.m)))
