"""Post-expiry test authority never reopens the original development grant."""
import json
import unittest
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

from mission_state import MissionStore
from mission_test_evidence import claim_live,current_bundle
from mission_post_verification import CAPABILITIES,SECONDS,status
from mission_goal_evaluation import build_contract
import test_mission_test_evidence as fixture


class PostVerificationTests(unittest.TestCase):
    setUp=fixture.MissionTestEvidenceTests.setUp
    cp=fixture.MissionTestEvidenceTests.cp
    observation=fixture.MissionTestEvidenceTests.observation

    def prepare(self):
        cp=self.cp()
        m=self.store.latest(self.policy)
        self.now=m["expires_at"]+1
        self.store.clock=lambda:self.now
        self.assertEqual(self.store.latest(self.policy)["status"],"expired")
        p=patch("mission_test_evidence.source_candidate",return_value={"fixture":True})
        p.start()
        self.addCleanup(p.stop)
        p=patch("mission_test_evidence.checkpoint",return_value=cp)
        p.start()
        self.addCleanup(p.stop)
        return cp

    def claim(self,*,post=True,owner=None,message=99201,policy=None,projects=None):
        return self.store.claim_test_evidence(self.m["mission_id"],message_id=message,
            owner_user_id=self.m["owner_user_id"] if owner is None else owner,
            policy=self.policy if policy is None else policy,
            projects={"demo"} if projects is None else projects,post=post)

    def raw_grant(self):
        with closing(self.store.journal._connect()) as db:
            return db.execute("SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                              (self.m["mission_id"],)).fetchone()

    def test_post_claim_and_observation_keep_original_grant_and_budget(self):
        cp=self.prepare()
        original=self.raw_grant()
        before=self.store.latest(self.policy)
        self.assertIsNone(self.claim(post=False))
        self.assertIsNone(self.claim(owner=-1))
        self.assertIsNone(self.claim(projects=set()))
        self.assertIsNone(self.claim(policy=replace(self.policy,generation=self.policy.generation+1)))
        request=self.claim()
        self.assertIsNotNone(request)
        after=self.store.latest(self.policy)
        g=after["post_verification"]
        self.assertEqual(g["capabilities"],CAPABILITIES)
        self.assertEqual(g["deadline"],self.now+SECONDS)
        self.assertEqual(request,{**cp,"post_verification_sha256":g["grant_sha256"]})
        self.assertEqual(self.raw_grant(),original)
        self.assertTrue(claim_live(after,request,self.policy,self.now))
        self.assertIsNone(self.claim(message=99202))
        self.assertTrue(self.store.finish_test_evidence(request,self.policy,projects={"demo"},
            observation=self.observation(request)))
        m=self.store.latest(self.policy)
        self.assertEqual(m["status"],"expired")
        self.assertEqual(self.raw_grant(),original)
        for k in ("used_tasks","used_worker_turns","used_decisions","task_ledger","integration"):
            self.assertEqual(before[k],m[k])
        self.assertIsNotNone(current_bundle(m))
        self.assertNotEqual(build_contract(before)["contract_sha256"],build_contract(m)["contract_sha256"])
        self.assertIn("Unittest attempts: 1/1 · observed",status(m,self.policy,self.now))
        self.assertIsNone(self.claim(message=99203))
        self.assertEqual(self.store.autonomous_preview(self.policy,self.f.facts)["reason"],"grant_not_live")
        reopened=MissionStore(self.store.journal,clock=self.store.clock)
        self.assertEqual(reopened.latest(self.policy)["post_verification"],g)
        self.assertEqual(reopened.latest(self.policy)["test_evidence"],m["test_evidence"])

    def test_deadline_fences_inflight_result(self):
        self.prepare()
        cp=self.claim()
        self.assertIsNotNone(cp)
        m=self.store.latest(self.policy)
        self.now=m["post_verification"]["deadline"]
        self.assertFalse(claim_live(m,cp,self.policy,self.now))
        self.assertTrue(self.store.finish_test_evidence(cp,self.policy,projects={"demo"},
            observation=self.observation(cp)))
        m=self.store.latest(self.policy)
        self.assertEqual(m["test_evidence"][0]["state"],"discarded")
        self.assertIsNone(current_bundle(m))
        self.assertIsNone(self.claim(message=99202))

    def test_generation_and_scope_fence_claim(self):
        self.prepare()
        cp=self.claim()
        m=self.store.latest(self.policy)
        p=replace(self.policy,generation=self.policy.generation+1)
        self.assertFalse(claim_live(m,cp,p,self.now))
        self.assertTrue(self.store.finish_test_evidence(cp,p,projects={"demo"},observation=self.observation(cp)))
        self.assertEqual(self.store.latest(p)["test_evidence"][0]["state"],"discarded")

    def test_restart_does_not_replay_or_regrant(self):
        self.prepare()
        cp=self.claim()
        self.store.recover_test_evidence()
        m=self.store.latest(self.policy)
        self.assertEqual(m["test_evidence"][0]["state"],"interrupted")
        self.assertFalse(claim_live(m,cp,self.policy,self.now))
        self.assertIsNone(self.claim(message=99202))
        self.assertFalse(self.store.finish_test_evidence(cp,self.policy,projects={"demo"},observation=self.observation(cp)))

    def test_post_grant_denied_for_active_or_non_expiry_terminal(self):
        self.assertIsNone(self.claim())
        self.prepare()
        with closing(self.store.journal._connect()) as db,db:
            db.execute("UPDATE missions SET status='revoked',end_reason='owner_revoked' WHERE mission_id=?",
                       (self.m["mission_id"],))
        self.assertIsNone(self.claim())
        self.assertFalse(self.store.latest(self.policy).get("post_verification"))
