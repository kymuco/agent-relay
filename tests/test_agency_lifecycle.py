"""Read-only lifecycle projection over actual simulation stores."""
from contextlib import closing
from dataclasses import replace
import tempfile
import unittest

from agency_lifecycle import native,shared,render
from simulation_mission import MissionLab
from test_simulation_native import NativeNode
from simulation_lab import propose,ignore,THREAD


class LifecycleTests(unittest.TestCase):
    def lab(self):
        tmp=tempfile.TemporaryDirectory(prefix="agentrelay-lifecycle-")
        self.addCleanup(tmp.cleanup)
        lab=MissionLab(tmp.name)
        return lab,NativeNode(lab,lab.a),NativeNode(lab,lab.b)

    def view(self,n,identity=""):
        return shared(n.node.dialogues,n._mission_policy(),owner=n.node.owner,
            identity=identity,missions=n.missions,paused=n.control.paused,
            artifact_projects={"demo"},test_projects={"demo"})

    def native(self,n):
        return native(n.missions.inspect(owner_user_id=n.node.owner),n._mission_policy(),
                      n.lab.now,paused=n.control.paused,artifact_projects={"demo"},test_projects={"demo"})

    def test_l01_negotiation_recovery_and_peer_wait(self):
        lab,a,b=self.lab()
        lab.join()
        a.node.queue("bad",propose)
        a.node.cognize()
        self.assertEqual(self.view(a)["state"],"recovering")
        self.assertEqual(self.view(b)["peer_runtime_state"],"unknown")
        a.node.cognize()
        lab.transfer(lab.a,lab.b)
        self.assertEqual(self.view(a)["reason"],"awaiting_plan_decision")
        lab.accept()
        self.assertEqual(self.view(a)["phase"],"native_launch")
        self.assertEqual(self.view(a)["state"],"ready")

    def test_l02_native_claim_ack_and_evidence_completion(self):
        lab,a,b=self.lab()
        lab.agree()
        a.tick()
        self.assertEqual(self.view(a)["native"]["phase"],"cognition")
        self.assertEqual(self.view(a)["native"]["reason"],"initial_cognition_armed")
        mid,d,wid=a.dispatch()
        self.assertEqual(self.native(a)["state"],"running")
        a.finish_worker(mid,d,wid,verified=True)
        self.assertEqual(self.native(a)["phase"],"review")
        a.review_finish()
        self.assertEqual(self.native(a)["phase"],"evidence")
        a.acquire_evidence()
        self.assertEqual(self.native(a)["phase"],"goal_evaluation")
        a.assess()
        self.assertEqual(self.native(a)["phase"],"completion")
        done=a.complete()
        self.assertEqual(self.native(a)["state"],"completed")
        a.tick()
        view=self.view(a)
        self.assertEqual(view["reason"],"awaiting_peer_result")
        self.assertEqual(view["native"]["completion_sha256"],done["completion"]["completion_sha256"])
        self.assertFalse(view["execution_authorized"])
        self.assertNotIn("def utility",render(view))

    def test_l03_unknown_assessment_and_semantic_repair_candidate(self):
        for status in ("unknown","partial"):
            with self.subTest(status=status):
                lab,a,b=self.lab()
                lab.agree()
                a.tick()
                a.finish_worker(*a.dispatch(),verified=True)
                a.review_finish()
                a.acquire_evidence()
                a.assess(status)
                v=self.native(a)
                self.assertEqual(v["state"],"blocked" if status=="unknown" else "ready")
                self.assertEqual(v["phase"],"goal_evaluation" if status=="unknown" else "semantic_repair")

    def test_l04_origin_unresolved_and_closed_effects_remain_visible(self):
        lab,a,b=self.lab()
        lab.agree()
        a.node.claim_launch()
        self.assertEqual(self.view(a)["state"],"reconciliation_required")
        e=a.node.store.say(a.node.peer,"example/repo","fixture",thread=THREAD)
        lab.github.fault[a.node.actor]="before"
        a.node.sync()
        self.assertEqual(self.view(a)["phase"],"delivery")
        a.node.control.stop()
        v=self.view(a)
        self.assertEqual(v["state"],"revoked")
        self.assertTrue(any(x.get("uncertain")==1 for x in v["outstanding"]))

    def test_l05_projection_does_not_refresh_or_mutate_grant(self):
        lab,a,b=self.lab()
        lab.agree()
        a.tick()
        original=a.missions.inspect(owner_user_id=a.node.owner)
        def dump():
            with closing(a.journal._connect()) as db:
                native_rows=list(db.iterdump())
            with closing(a.node.store.connect()) as db:
                shared_rows=list(db.iterdump())
            return native_rows,shared_rows
        lab.advance(original["expires_at"]-lab.now)
        before=dump()
        self.assertEqual(self.native(a)["state"],"expired")
        self.assertEqual(self.native(a)["recorded_state"],"active")
        self.assertEqual(self.view(a),self.view(a))
        self.assertEqual(before,dump())
        self.assertEqual(a.missions.inspect(owner_user_id=a.node.owner),original)
        self.assertIsNone(a.missions.inspect(owner_user_id=b.node.owner))
        self.assertIsNone(shared(a.node.dialogues,replace(a._mission_policy(),
            owners=frozenset({b.node.owner})),owner=b.node.owner,identity=lab.manifest["mission_id"]))
        self.assertIsNone(self.view(a,"not-an-id"))

    def test_l06_joint_completion_remains_history_after_expiry_and_stop(self):
        lab,a,b=self.lab()
        lab.produce_both()
        for n in (lab.a,lab.b):
            lab.review(n)
            lab.goal(n)
        lab.pump_integration()
        lab.pump_completion()
        v=self.view(a)
        self.assertEqual(v["state"],"completed")
        self.assertEqual(v["completion_sha256"],self.view(b)["completion_sha256"])
        lab.advance(1801)
        a.node.control.stop()
        self.assertEqual(self.view(a)["state"],"completed")
        self.assertEqual(self.view(a)["completion_sha256"],v["completion_sha256"])

    def test_l07_joint_negative_vote_not_completion(self):
        lab,a,b=self.lab()
        lab.produce_both()
        for n in (lab.a,lab.b):
            lab.review(n)
        lab.pump_integration()
        lab.goal(lab.a)
        lab.goal(lab.b,"unknown")
        lab.pump_completion()
        self.assertEqual(self.view(a)["state"],"blocked")
        self.assertEqual(self.view(b)["reason"],"joint_assessment_blocked")
        self.assertIsNone(self.view(b)["completion_sha256"])

    def test_l08_launch_deadline_and_project_gate(self):
        lab,a,b=self.lab()
        lab.agree()
        view=self.view(a)
        self.assertEqual(view["readiness"],"candidate_only")
        self.assertEqual(view["process_liveness"],"unknown")
        self.assertEqual(view["native_lookup"],"not_observed")
        disabled=shared(a.node.dialogues,a._mission_policy(),owner=a.node.owner,
                        missions=a.missions,test_projects=set())
        self.assertEqual(disabled["reason"],"native_project_not_admitted")
        lab.advance(1500)
        v=self.view(a)
        self.assertEqual(v["state"],"blocked")
        self.assertEqual(v["reason"],"insufficient_launch_time")

    def test_l09_unknown_store_vs_unresolved_claim_and_terminal(self):
        lab,a,b=self.lab()
        lab.agree()
        claim=a.node.claim_launch()
        self.assertIsNotNone(claim)
        v=shared(a.node.dialogues,a._mission_policy(),owner=a.node.owner,
                 missions=None,test_projects={"demo"})
        self.assertEqual(v["state"],"unknown")
        self.assertEqual(v["native_lookup"],"store_unavailable")
        self.assertEqual(self.view(a)["state"],"reconciliation_required")
        lab.advance(1801)
        v=self.view(a)
        self.assertEqual(v["state"],"expired")
        self.assertIn(dict(lane="native_launch",state="claimed"),v["outstanding"])
        self.assertFalse(v["execution_authorized"])

    def test_l10_claimed_evidence_and_other_pending_operations(self):
        lab,a,b=self.lab()
        lab.agree()
        a.tick()
        a.finish_worker(*a.dispatch(),verified=True)
        a.review_finish()
        v=self.native(a)
        self.assertEqual(v["reason"],"regression_candidate")
        p=a._mission_policy()
        cp=a.missions.claim_regression(p)
        snap=a.missions.claim_snapshot(p)
        self.assertIsNotNone(cp)
        self.assertIsNotNone(snap)
        v=self.native(a)
        self.assertEqual(v["state"],"running")
        self.assertEqual(v["process_liveness"],"unknown")
        self.assertIn(dict(lane="regression_evidence",state="claimed",task_no=1),v["outstanding"])
        self.assertIn(dict(lane="project_snapshots",state="claimed",task_no=1),v["outstanding"])
        lab.advance(a.latest()["expires_at"]-lab.now)
        v=self.native(a)
        self.assertEqual(v["state"],"expired")
        self.assertEqual(len(v["outstanding"]),2)

    def test_l11_revision_and_peer_review_are_not_joint_completion(self):
        lab,a,b=self.lab()
        lab.produce_both()
        lab.review(lab.a)
        lab.review(lab.b,"revise")
        lab.pump_integration()
        v=self.view(a)
        self.assertEqual(v["phase"],"revision")
        self.assertEqual(v["reason"],"revision_queued")
        self.assertIsNone(v["completion_sha256"])
        claim=a.node.claim_launch()
        self.assertIsNotNone(claim)
        self.assertEqual(self.view(a)["reason"],"revision_origin_unconfirmed")
        self.assertIn(dict(lane="revision_launch",state="claimed"),self.view(a)["outstanding"])

    def test_l12_fresh_store_origin_lookup_does_not_create_table(self):
        lab,a,b=self.lab()
        lab.agree()
        with closing(a.journal._connect()) as db:
            before=list(db.iterdump())
        self.assertIsNone(a.missions.inspect(owner_user_id=a.node.owner,shared_origin=a.origin()))
        self.assertEqual(self.view(a)["native_lookup"],"not_observed")
        with closing(a.journal._connect()) as db:
            self.assertEqual(before,list(db.iterdump()))
        a.tick()
        self.assertEqual(a.missions.inspect(owner_user_id=a.node.owner,
            shared_origin=a.origin())["mission_id"],a.latest()["mission_id"])
