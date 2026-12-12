"""AR3a: preserve verified historical artifacts without accepting their tasks."""
from unittest import TestCase
from mission_state import MissionStore
from project_task_results import terminal_context
from test_project_gateway_lifecycle import AgencyRemoteLifecycleTests
from test_mission_remote_lifecycle import RemoteLifecycleTests
import json


class HistoricalArtifactTests(TestCase):
    make_loop=AgencyRemoteLifecycleTests.make_loop
    fixture_review_action="wait"

    def setUp(self):
        RemoteLifecycleTests.setUp(self)
        self.a=self.f.agency
        self.outcome=self.store.settle_agency_mission(self.policy,idle=True)
        self.assertEqual(self.outcome["reason"],"agency_remote_review_stop")

    def context(self):
        f=self.a.f
        with f.k.transaction() as db:
            return f.l._context(db,f.oid,10,self.policy)["task_results"]["items"][0]

    def test_negative_review_preserves_exact_artifact_not_acceptance(self):
        item=self.context()
        artifact=item["artifact"]
        self.assertEqual(artifact["head_sha"],self.head)
        self.assertEqual(artifact["branch"],self.b.grant.branch)
        self.assertEqual(artifact["base_sha"],self.b.grant.base_sha)
        self.assertEqual(artifact["changed_paths"],list(self.b.grant.paths))
        self.assertEqual(artifact["verification"],"passed")
        self.assertEqual(artifact["acceptance"],"not_accepted")
        self.assertEqual(artifact["current_remote_state"],"unknown")
        self.assertEqual(artifact["integration"],"isolated_at_observation")
        self.assertEqual(artifact["review_action"],"wait")
        self.assertFalse(artifact["execution_authorized"])
        self.assertFalse(artifact["semantic_certification"])
        self.assertIsNone(item["completion_sha256"])
        self.assertNotIn("remote_result",item)
        self.assertNotIn(self.raw.decode(),json.dumps(item))
        self.assertEqual(self.a.f.g.snapshot(self.a.f.oid,owner=10,policy=self.policy)["tasks"][0]["state"],"open")

    def test_restart_preserves_artifact_no_model_or_worker_replay(self):
        before=self.context()
        MissionStore(self.store.journal,clock=self.store.clock)
        self.assertEqual(self.context(),before)

    def test_corrupt_acquisition_cannot_be_promoted_to_verified_artifact(self):
        with self.a.f.k.transaction(write=True) as db:
            db.execute("UPDATE mission_remote_evidence SET observation_sha256=? WHERE mission_id=?",
                       ("0"*64,self.mid))
        self.assertNotIn("artifact",self.context())

    def test_missing_acquisition_not_reported_as_verified(self):
        with self.a.f.k.transaction(write=True) as db:
            db.execute("DELETE FROM mission_remote_evidence WHERE mission_id=?",(self.mid,))
        self.assertNotIn("artifact",self.context())

    def test_corrupt_gateway_binding_not_reported_as_verified(self):
        with self.a.f.k.transaction(write=True) as db:
            db.execute("UPDATE gateway_authorities SET digest=? WHERE authority_id=?",("0"*64,self.mid))
        self.assertNotIn("artifact",self.context())
