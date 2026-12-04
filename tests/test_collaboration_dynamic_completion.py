"""Bilateral completion: actual ledgers/transport, controlled Git/CI/model observations."""
from contextlib import closing
from copy import deepcopy
import unittest

from collaboration_dynamic_completion import Completion,PROTOCOL
from collaboration_dynamic_objective import ObjectiveAssessment
from collaboration_commitment_negotiation import read_message
from collaboration_protocol import decode,manifest_digest
from test_collaboration_dynamic_evidence import HEAD,TREE,PARENT,PARENT_TREE,BLOB
from test_collaboration_natural import REPO
import test_collaboration_dynamic_chain as fixture


class CompletionTests(unittest.TestCase):
    setUp=fixture.ChainTests.setUp
    node=fixture.ChainTests.node
    tick=fixture.ChainTests.tick
    accept=fixture.ChainTests.accept
    view=fixture.ChainTests.view
    setup_bridge=fixture.ChainTests.setup_bridge
    offer_dev=fixture.ChainTests.offer_dev
    accepted=fixture.ChainTests.accepted
    enable=fixture.ChainTests.enable
    step=fixture.ChainTests.step
    latest=fixture.ChainTests.latest
    rows=fixture.ChainTests.rows
    report_tick=fixture.ChainTests.report_tick
    setup_review=fixture.ChainTests.setup_review
    review_tick=fixture.ChainTests.review_tick
    review_row=fixture.ChainTests.review_row
    configure_ci=fixture.ChainTests.configure_ci
    completed_root=fixture.ChainTests.completed_root
    review_root=fixture.ChainTests.review_root

    def enable_completion(self,n):
        n.objective_assessment=ObjectiveAssessment(n)
        n.neg.objective_assessment_enabled=True
        n.objective_completion=Completion(n)

    def git_a(self):
        original=self.a.request
        def request(path,body=None):
            if "/git/" not in path:
                return original(path,body)
            self.assertIsNone(body)
            root=f"/repos/{REPO}/git/"
            if path==root+"commits/"+HEAD:
                return dict(sha=HEAD,tree={"sha":TREE},parents=[{"sha":PARENT}]),""
            if path==root+"commits/"+PARENT:
                return dict(sha=PARENT,tree={"sha":PARENT_TREE},parents=[]),""
            if path==root+"trees/"+TREE+"?recursive=1":
                return dict(sha=TREE,truncated=False,tree=[
                    dict(path="a.py",sha=BLOB,type="blob",mode="100644")]),""
            if path==root+"trees/"+PARENT_TREE+"?recursive=1":
                return dict(sha=PARENT_TREE,truncated=False,tree=[]),""
            raise AssertionError(path)
        self.a.request=request
        self.configure_ci(self.a)

    def assess(self,data):
        v=data["checkpoint"]
        refs=[f["id"] for f in v["facts"] if
            f["kind"] in ("local_native_observation","local_verified_dependency_observation")]
        self.assertEqual(len(refs),1)
        self.assertEqual(v["reported_heads"],[HEAD])
        return dict(checkpoint_sha256=data["checkpoint_sha256"],recommendation="stop_candidate",
            criteria=[dict(index=0,status="supported",reason="Controlled local evidence",references=refs)],
            summary="Candidate supported, not semantic certification.")

    def prepare(self):
        self.completed_root()
        self.review_root()
        self.assertTrue(self.tick(self.b))  # acknowledged root result
        self.assertEqual(len(self.remote.posts),4)
        self.git_a()
        for n in (self.a,self.b):
            self.enable_completion(n)
            self.assertTrue(self.tick(n,self.assess))
            with closing(n.store.connect()) as db:
                self.assertEqual(db.execute("SELECT state FROM dynamic_objective_assessments").fetchone(),("assessed",))

    def state(self,n):
        with closing(n.store.connect()) as db:
            return db.execute("""SELECT x.state FROM dynamic_completion_intents i
                JOIN dynamic_outbox x ON x.id=i.event_id""").fetchone()

    def record(self,n):
        with closing(n.store.connect()) as db:
            r=db.execute("SELECT body FROM dynamic_objective_completions WHERE objective_id=?",(self.m["id"],)).fetchone()
            return decode(r[0]) if r else None

    def test_z01_both_votes_same_exact_result_close_local_objectives(self):
        self.prepare()
        self.assertTrue(self.tick(self.a))
        self.assertEqual(self.state(self.a),("sent",))
        self.assertEqual(read_message(self.remote.posts[-1]["body"])["protocol"],PROTOCOL)
        self.assertIsNone(self.record(self.a))
        self.assertTrue(self.view(self.a)["authority_live"])
        self.assertTrue(self.tick(self.b))
        self.assertIsNone(self.record(self.b))
        self.assertEqual(len(self.remote.posts),6)
        self.assertTrue(self.tick(self.a))
        self.assertTrue(self.tick(self.b))
        a,b=self.record(self.a),self.record(self.b)
        self.assertIsNotNone(a)
        self.assertEqual(a,b)
        self.assertEqual(a["completion_sha256"],manifest_digest({k:v for k,v in a.items() if k!="completion_sha256"}))
        self.assertEqual(a["candidate"]["head_sha"],HEAD)
        self.assertFalse(a["semantic_certification"])
        self.assertFalse(a["merge_authorized"])
        self.assertTrue(self.view(self.a)["objective_completed"])
        self.assertFalse(self.view(self.a)["authority_live"])
        self.assertFalse(self.tick(self.a))
        self.assertEqual(len(self.remote.posts),6)

    def test_z02_lost_vote_receipt_restart_reconciles_without_repost(self):
        self.prepare()
        self.remote.lose=True
        with self.assertRaises(OSError):
            self.tick(self.a)
        self.assertEqual(self.state(self.a),("claimed",))
        self.a=self.node("ragna")
        self.enable_completion(self.a)
        self.assertFalse(self.tick(self.a))
        self.assertEqual(self.state(self.a),("sent",))
        self.assertEqual(len(self.remote.posts),5)
        self.assertTrue(self.tick(self.b))
        self.assertTrue(self.tick(self.a))
        self.assertTrue(self.tick(self.b))
        self.assertEqual(self.record(self.a),self.record(self.b))

    def test_z03_different_ci_observations_never_finalize(self):
        self.prepare()
        self.assertTrue(self.tick(self.a))
        # Same candidate SHA, but different observed selected job identity.
        self.job["id"]=13
        self.assertTrue(self.tick(self.b))
        self.assertFalse(self.tick(self.a))
        self.assertFalse(self.tick(self.b))
        self.assertIsNone(self.record(self.a))
        self.assertIsNone(self.record(self.b))
        self.assertEqual(len(self.remote.posts),6)

    def test_z04_removed_vote_marker_blocks_completion(self):
        self.prepare()
        self.assertTrue(self.tick(self.a))
        self.assertTrue(self.tick(self.b))
        self.remote.comments[-2]["body"]="Edited vote"
        self.assertFalse(self.tick(self.a))
        self.assertIsNone(self.record(self.a))
        self.assertFalse(self.view(self.a)["objective_completed"])

    def test_z05_failed_ci_blocks_new_vote_and_stop_blocks_publication(self):
        self.prepare()
        self.job["conclusion"]="failure"
        self.tick(self.a,{"action":"wait"})
        self.assertIsNone(self.state(self.a))
        self.assertEqual(len(self.remote.posts),4)
        self.job["conclusion"]="success"
        self.control.stop()
        self.assertFalse(self.tick(self.a))
        self.assertIsNone(self.state(self.a))
        self.assertEqual(len(self.remote.posts),4)
