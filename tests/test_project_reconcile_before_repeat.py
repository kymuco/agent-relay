"""AR3b: a rephrased plan must not repeat a known or uncertain mutation.

Real standing agency / Gateway lifecycle, only provider effects simulated.
"""
from unittest import TestCase
from test_project_adaptive_planning import AdaptiveTests
from test_project_gateway_planning import op


class ReconcileBeforeRepeatTests(TestCase):
    fixture_review_action="wait"
    make_loop=AdaptiveTests.make_loop
    preview=AdaptiveTests.preview
    used=AdaptiveTests.used

    def setUp(self):
        AdaptiveTests.setUp(self)
        self.assertEqual(self.store.settle_agency_mission(self.policy,idle=True)["reason"],
                         "agency_remote_review_stop")
        self.assertEqual(self.used(),{"plan":1,"mission":1})

    def replan(self):
        f=self.a.f
        self.assertEqual(self.a.tick()["kind"],"plan")
        c=f.l.claim(f.p)
        self.assertIsNotNone(c)
        self.assertTrue(f.l.record_source(c,f.p,self.s.source))
        edit=op("first","a.py",action="revise")
        edit["description"]="Rephrase the previously attempted improvement"
        edit["priority"]=100
        d=dict(request_sha256=c["request_sha256"],source_sha256=self.s.sha,
               reason="Reconsider",ops=[edit])
        self.assertTrue(f.l.finish(c,f.p,decision=d,cid="changed-plan"))
        self.assertEqual(f.l.status(c["id"],owner=10,policy=f.p)["state"],"applied")
        self.assertEqual(self.used(),{"plan":2,"mission":1})

    def test_verified_prior_artifact_skips_rephrased_task_and_runs_independent_work(self):
        self.replan()
        v=self.preview()
        self.assertEqual(v["candidate"]["task_key"],"second")
        self.assertEqual(self.a.tick()["kind"],"mission")
        self.assertEqual(self.store.latest(self.policy)["agency_origin"]["task_key"],"second")
        self.assertEqual(self.used(),{"plan":2,"mission":2})

    def test_uncertain_mutation_is_not_permission_to_repeat(self):
        # Simulate an unresolved submission in the trusted test journal.
        # Do not claim this synthetic state is a verified artifact.
        with self.a.f.k.transaction(write=True) as db:
            db.execute("DELETE FROM mission_remote_evidence WHERE mission_id=?",(self.mid,))
            db.execute("UPDATE gateway_operations SET state='uncertain',result=NULL "
                       "WHERE authority_id=? AND operation='commit_files'",(self.mid,))
        self.replan()
        self.assertEqual(self.preview()["candidate"]["task_key"],"second")

    def test_no_recorded_commit_effect_does_not_invent_a_reconciliation_hold(self):
        # Controlled counterfactual: no commit was submitted.
        with self.a.f.k.transaction(write=True) as db:
            db.execute("DELETE FROM mission_remote_evidence WHERE mission_id=?",(self.mid,))
            db.execute("UPDATE gateway_operations SET state='not_submitted',result=NULL "
                       "WHERE authority_id=? AND operation='commit_files'",(self.mid,))
        self.replan()
        self.assertEqual(self.preview()["candidate"]["task_key"],"first")

    def test_only_overlapping_work_left_explains_block_without_debit(self):
        f=self.a.f
        # Owner cancels the independent task; the model then rephrases first.
        f.g.revise(self.s.oid,dict(base_revision=self.s.view()["revision"],
            ops=[dict(op="cancel",key="second",reason="Not needed")]),
            owner=10,policy=f.p,message_id=100)
        self.replan()
        v=self.preview()
        self.assertIsNone(v["candidate"])
        self.assertEqual(v["reason"],"historical_effect_reconciliation_required")
        self.assertEqual(v["reconciliation_tasks"],["first"])
        self.assertIsNone(self.a.tick())
        self.assertEqual(self.used(),{"plan":2,"mission":1})
        self.assertEqual(self.s.view()["tasks"][0]["state"],"open")
