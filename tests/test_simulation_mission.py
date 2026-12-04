"""End-to-end shared Host phases with controlled external observations."""
from contextlib import closing
from copy import deepcopy
import tempfile
import unittest

import collaboration_integration as integration
from collaboration_protocol import manifest_digest
from simulation_mission import MissionLab
from simulation_lab import BASE


class MissionSimulationTests(unittest.TestCase):
    def lab(self):
        tmp=tempfile.TemporaryDirectory(prefix="agentrelay-full-")
        self.addCleanup(tmp.cleanup)
        lab=MissionLab(tmp.name)
        lab.produce_both()
        return lab

    def reviewed(self,lab):
        for node in (lab.a,lab.b):
            lab.review(node)
        lab.pump_integration()
        self.assertIn(lab.result_branch,lab.github.refs)

    def assert_completed(self,lab):
        a,b=lab.result(lab.a),lab.result(lab.b)
        self.assertEqual(a[0],"completed")
        self.assertEqual(a,b)
        done=a[1]
        self.assertFalse(done["semantic_certification"])
        self.assertFalse(done["merge_authorized"])
        self.assertFalse(done["execution_authorized"])
        self.assertEqual(done["completion_sha256"],manifest_digest(
            {k:v for k,v in done.items() if k!="completion_sha256"}))
        self.assertEqual(set(done["votes"]),{"ragna","silverwolf"})
        self.assertEqual(done["checkpoint"]["head_sha"],lab.github.refs[lab.result_branch])
        self.assertEqual(lab.github.refs["main"],BASE["sha"])
        self.assertTrue(all(n==1 for n in lab.github.effects.values()))
        self.assertEqual(lab.a.session()["state"],"closed")
        self.assertEqual(lab.b.session()["state"],"closed")
        self.assertEqual(len(lab.test_calls),2)
        return done

    def test_m01_shared_completion_and_no_replayed_effects(self):
        lab=self.lab()
        self.reviewed(lab)
        for node in (lab.a,lab.b):
            lab.goal(node)
        lab.pump_completion()
        done=self.assert_completed(lab)
        tree=lab.github.commits[done["checkpoint"]["head_sha"]]["tree"]["sha"]
        self.assertEqual(set(lab.github.trees[tree]),{"a.py","b.py"})
        before=deepcopy(lab.github.effects)
        for node in (lab.a,lab.b):
            node.restart()
        lab.pump_integration()
        lab.pump_completion()
        self.assertEqual(lab.github.effects,before)
        self.assertEqual(len(lab.model_calls),4)
        self.assert_completed(lab)

    def test_m02_peer_revision_then_exact_joint_completion(self):
        lab=self.lab()
        a,b=lab.a,lab.b
        old=deepcopy(a.plan()["result"])
        lab.review(a)
        lab.review(b,"revise")
        lab.pump_integration()
        self.assertNotIn(lab.result_branch,lab.github.refs)
        correction=a.claim_launch()
        self.assertIsNotNone(correction)
        self.assertEqual(correction["origin"]["revision"]["previous_head"],old["head_sha"])
        self.assertEqual(correction["origin"]["paths"],["a.py"])
        self.assertEqual(correction["origin"]["deadline"],lab.manifest["deadline"])
        self.assertIsNone(a.claim_launch())
        fixed=lab.produce(a,correction,text="def utility():\n    return 3\n")
        lab.transfer(a,b)
        lab.review(b)
        lab.pump_integration()
        self.assertEqual(lab.github.refs[old["branch"]],old["head_sha"])
        self.assertEqual(lab.github.commits[fixed["integration"]["head_sha"]]["parents"],
                         [{"sha":old["head_sha"]}])
        self.assertIsNone(a.claim_launch())
        self.assertIsNone(b.claim_launch())
        for node in (a,b):
            lab.goal(node)
        lab.pump_completion()
        done=self.assert_completed(lab)
        self.assertEqual(done["checkpoint"]["task_heads"]["ragna"],fixed["integration"]["head_sha"])

    def test_m03_negative_or_incomplete_test_observation_blocks_completion(self):
        for outcome in ("failed","skipped"):
            with self.subTest(outcome=outcome):
                lab=self.lab()
                self.reviewed(lab)
                lab.test_outcomes[lab.b.actor]=outcome
                lab.goal(lab.a)
                lab.pump_completion()
                self.assertEqual(lab.result(lab.a),("blocked",None))
                self.assertEqual(lab.result(lab.b),("blocked",None))
                self.assertEqual(len(lab.test_calls),2)
                self.assertFalse(any(c["actor"]==lab.b.actor and c["purpose"]=="collaboration.shared_goal"
                                     for c in lab.model_calls))

    def test_m04_negative_semantic_vote_blocks_both(self):
        lab=self.lab()
        self.reviewed(lab)
        lab.goal(lab.a)
        lab.goal(lab.b,"unknown")
        lab.pump_completion()
        self.assertEqual(lab.result(lab.a),("blocked",None))
        self.assertEqual(lab.result(lab.b),("blocked",None))
        self.assertEqual(lab.github.refs["main"],BASE["sha"])

    def test_m05_result_ref_lost_response_reconciles_after_restart(self):
        lab=self.lab()
        lab.github.lose_result_ref=True
        for node in (lab.a,lab.b):
            lab.review(node)
        lab.pump_integration(rounds=2)
        self.assertIn(lab.result_branch,lab.github.refs)
        lab.a.restart()
        lab.pump_integration()
        for node in (lab.a,lab.b):
            lab.goal(node)
        lab.pump_completion()
        self.assert_completed(lab)
        self.assertEqual(lab.github.effects[(lab.a.actor,"ref",lab.result_branch)],1)

    def test_m06_stop_during_verification_no_local_vote_or_completion(self):
        lab=self.lab()
        self.reviewed(lab)
        lab.stop_on_verify.add(lab.a.actor)
        lab.completion_tick(lab.a)
        self.assertTrue(lab.a.control.paused)
        self.assertEqual(lab.result(lab.a),("unresolved",None))
        lab.a.restart()
        lab.completion_tick(lab.a)
        self.assertEqual(len(lab.test_calls),1)
        self.assertEqual(lab.a.store.pending(),[])
        self.assertFalse(any(c["purpose"]=="collaboration.shared_goal" for c in lab.model_calls))

    def test_m07_changed_task_head_blocks_integration(self):
        lab=self.lab()
        r=lab.b.plan()["result"]
        lab.github.refs[r["branch"]]=BASE["sha"]
        lab.pump_integration()
        self.assertNotIn(lab.result_branch,lab.github.refs)
        self.assertIn("blocked_or_reconciliation_required",integration.status(lab.a.dialogues))
        self.assertIn("blocked_or_reconciliation_required",integration.status(lab.b.dialogues))
        self.assertEqual(lab.model_calls,[])
        self.assertEqual(lab.test_calls,[])

    def test_m08_unavailable_review_not_replayed_after_restart(self):
        lab=self.lab()
        lab.queue_model(lab.a,"collaboration.peer_review",OSError("fixture model unavailable"))
        lab.review(lab.b)
        lab.pump_integration()
        lab.a.restart()
        lab.pump_integration()
        self.assertNotIn(lab.result_branch,lab.github.refs)
        self.assertEqual(sum(c["actor"]==lab.a.actor for c in lab.model_calls),1)
        self.assertIn("blocked_or_reconciliation_required",integration.status(lab.a.dialogues))
        self.assertEqual(lab.test_calls,[])
