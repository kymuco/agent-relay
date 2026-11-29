import copy
import json
import unittest

from mission_goal_evaluation import build_contract, parse_evaluation, contract_status, GoalEvaluationError
from mission_continuation import digest
import test_mission_autonomous_loop as fixture
from mission_regression import compare_trees
from test_mission_regression import BEFORE, AFTER


class GoalEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.AutonomousLoopTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.second_reviewed()
        self.f.complete_native("1"*40,"2"*40)
        self.m=self.f.review(fixture.FINISH)
        self.store,self.policy=self.f.store,self.f.policy

    def response(self,status="unknown",refs=None):
        c=build_contract(self.m)
        return dict(schema_version=1,manifest_sha256=c["manifest_sha256"],contract_sha256=c["contract_sha256"],
            criteria=[dict(criterion_id=x["criterion_id"],status=status,reason="Fixture assessment",
                           evidence_ids=list(refs or [])) for x in c["criteria"]])

    def parse(self,data):
        return parse_evaluation(json.dumps(data),self.m)

    def test_stable_contract_original_criteria_and_no_mutation(self):
        before=copy.deepcopy(self.m)
        c=build_contract(self.m)
        self.assertEqual(c,build_contract(self.store.latest(self.policy)))
        self.assertEqual(self.m,before)
        self.assertEqual([x["text"] for x in c["criteria"]],self.m["criteria"])
        self.assertEqual(c["contract_sha256"],digest({k:v for k,v in c.items() if k!="contract_sha256"}))
        self.assertFalse(c["formal_finish_authorized"])
        self.assertIn(c["contract_sha256"],contract_status(self.m))
        self.assertEqual(self.store.autonomous_preview(self.policy,self.f.facts)["reason"],"propose_finish")

    def test_unknown_and_satisfied_are_assessment_only(self):
        r=self.parse(self.response())
        self.assertFalse(r["all_satisfied"])
        self.assertEqual(r["counts"]["unknown"],len(self.m["criteria"]))
        r=self.parse(self.response("satisfied",["T03.lineage"]))
        self.assertTrue(r["all_satisfied"])
        self.assertFalse(r["formal_finish_authorized"])
        self.assertFalse(r["execution_authorized"])
        self.assertTrue(r["assessment_only"])
        self.assertEqual(r["evaluation_sha256"],digest({k:v for k,v in r.items() if k!="evaluation_sha256"}))

    def test_missing_duplicate_and_foreign_criteria(self):
        d=self.response()
        d["criteria"].pop()
        with self.assertRaisesRegex(GoalEvaluationError,"criterion_coverage"):
            self.parse(d)
        d=self.response()
        d["criteria"][0]["criterion_id"]="C99"
        with self.assertRaisesRegex(GoalEvaluationError,"criterion_identity"):
            self.parse(d)
        d=self.response()
        if len(d["criteria"])>1:
            d["criteria"][1]["criterion_id"]=d["criteria"][0]["criterion_id"]
            with self.assertRaisesRegex(GoalEvaluationError,"criterion_identity"):
                self.parse(d)

    def test_unknown_evidence_and_context_cannot_be_promoted(self):
        for refs,code in ((["T99.lineage"],"evidence_identity"),
                          (["T03.lineage","T03.lineage"],"evidence_identity"),
                          (["T03.O1.local"],"observed_evidence_required"),
                          (["M01"],"observed_evidence_required"),
                          ([],"observed_evidence_required")):
            with self.subTest(refs=refs),self.assertRaisesRegex(GoalEvaluationError,code):
                self.parse(self.response("satisfied",refs))
        self.assertEqual(self.parse(self.response("unknown",["T03.O1.local"]))["counts"]["unknown"],
                         len(self.m["criteria"]))

    def test_worker_claim_not_host_observation(self):
        self.m["task_ledger"][-1]["result"]["result"]["developer_summary"]="Everything passed"
        c=build_contract(self.m)
        e=next(e for e in c["evidence"] if e["evidence_id"]=="T03.worker")
        self.assertEqual(e["state"],"reported")
        with self.assertRaisesRegex(GoalEvaluationError,"observed_evidence_required"):
            self.parse(self.response("satisfied",["T03.worker"]))

    def test_stale_contract_after_new_observation(self):
        old=self.response()
        cp=self.store.claim_regression(self.policy)
        self.assertTrue(self.store.finish_regression(cp,self.policy,observation=compare_trees(BEFORE,AFTER)))
        self.m=self.store.latest(self.policy)
        with self.assertRaisesRegex(GoalEvaluationError,"contract_mismatch"):
            self.parse(old)
        self.assertIn("T03.regression",[e["evidence_id"] for e in build_contract(self.m)["evidence"]
                                        if e["state"]=="observed"])

    def test_strict_schema_limits_and_duplicate_json_keys(self):
        d=self.response()
        d["finish"]=True
        with self.assertRaisesRegex(GoalEvaluationError,"format_fields"):
            self.parse(d)
        d=self.response()
        d["schema_version"]=True
        with self.assertRaisesRegex(GoalEvaluationError,"format_fields"):
            self.parse(d)
        d=self.response()
        d["criteria"][0]["reason"]="x"*801
        with self.assertRaisesRegex(GoalEvaluationError,"criterion_reason"):
            self.parse(d)
        with self.assertRaisesRegex(GoalEvaluationError,"format_json"):
            parse_evaluation('{"schema_version":1,"schema_version":1}',self.m)
        with self.assertRaisesRegex(GoalEvaluationError,"format_length"):
            parse_evaluation("x"*24001,self.m)

    def test_order_normalized_without_changing_original_text(self):
        d=self.response()
        expected=self.parse(d)
        d["criteria"].reverse()
        self.assertEqual(self.parse(d),expected)
