"""Opt-in acquisition: original message authorizes one claim per lane."""
import json
import unittest
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

from mission_auto_evidence import AUTO_EVIDENCE, next_lane, readiness, native_test
from mission_finish import AUTO_COMPLETION
from mission_goal_state import goal_candidate
from mission_continuation import digest
from mission_state import MissionStore, MissionRejected, MissionRequest
from mission_regression import GROUPS
from mission_scope_evidence import _observation
from mission_source_evidence import current_bundle as source_bundle
import test_mission_source_evidence as source_fixture
import test_mission_test_evidence as test_fixture


class AutoEvidenceTests(unittest.TestCase):
    setUp=source_fixture.SourceEvidenceTests.setUp
    response=source_fixture.SourceEvidenceTests.response
    source_cp=source_fixture.SourceEvidenceTests.prepare
    source_observation=source_fixture.SourceEvidenceTests.observation
    _test_cp=test_fixture.MissionTestEvidenceTests.cp
    _test_observation=test_fixture.MissionTestEvidenceTests.observation

    def prepare(self,*,native=True,optin=True):
        # Persist the fixture as if it were originally issued with the new
        # opt-in. Production code never modifies an existing grant.
        m=self.store.latest(self.policy)
        if optin:
            with closing(self.store.journal._connect()) as db,db:
                raw=db.execute("SELECT grant_body FROM missions WHERE mission_id=?",(m["mission_id"],)).fetchone()[0]
                grant=json.loads(raw)
                grant.update(evidence_policy=dict(AUTO_EVIDENCE),completion_policy=dict(AUTO_COMPLETION))
                db.execute("UPDATE missions SET grant_body=? WHERE mission_id=?",(json.dumps(grant),m["mission_id"]))
        self.sc=self.source_cp()
        self.tc=self._test_cp()
        self.now=int(self.store.clock())
        self.store.clock=lambda:self.now
        # Existing fixtures have synthetic unverified artifacts. Mock the
        # checkpoint projections only; storage, claim order and result gates are real.
        counts={g:dict(added=0,modified=0,removed=0,unchanged=0) for g in GROUPS}
        counts["other"]["added"]=1
        c=dict(task_no=1,parent_sha="a"*40,commit_sha=self.sc["commit_sha"],
            comparison_sha256="b"*64,counts=counts)
        self.qc=dict(mission_id=m["mission_id"],generation=m["generation"],project=m["project"],
            repository=m["repository"],branch=self.sc["branch"],commit_sha=self.sc["commit_sha"],
            manifest_sha256=self.sc["manifest_sha256"],intent_sha256=self.sc["intent_sha256"],
            reference_paths=["engine.py"],reference_kind="required_artifact_paths_not_original_allowlist",
            commits=[c],budget_limits={},task_budget_used={})
        for name,value in (
            ("mission_source_evidence.checkpoint",self.sc),
            ("mission_test_evidence.checkpoint",self.tc),
            ("mission_scope_evidence.checkpoint",self.qc),
            ("mission_auto_evidence.native_test",{"status":"passed"} if native else None)):
            p=patch(name,return_value=value)
            p.start()
            self.addCleanup(p.stop)
        return self.store.latest(self.policy)

    def lane(self):
        return next_lane(self.store.latest(self.policy),self.policy,self.now,
            artifact_projects={"demo"},test_projects={"demo"})[0]

    def claim(self,lane,*,automatic=True,owner=None,message=None,policy=None):
        m=self.store.latest(self.policy)
        return getattr(self.store,"claim_"+lane+"_evidence")(m["mission_id"],
            owner_user_id=m["owner_user_id"] if owner is None else owner,
            message_id=m["message_id"] if message is None else message,
            policy=self.policy if policy is None else policy,projects={"demo"},automatic=automatic)

    def source_done(self):
        self.assertEqual(self.claim("source"),self.sc)
        self.assertTrue(self.store.finish_source_evidence(self.sc,self.policy,projects={"demo"},
            observation=self.source_observation(self.sc)))
        self.assertIsNotNone(source_bundle(self.store.latest(self.policy)))

    def scope_done(self):
        req=self.claim("scope")
        self.assertIsNotNone(req)
        self.assertEqual(req["authority"]["mode"],"automatic_active_read_only")
        c=self.qc["commits"][0]
        changes=[dict(path="engine.py",before=None,after=["blob","100644","c"*40],change="added")]
        o=_observation(req,[dict(task_no=1,parent_sha=c["parent_sha"],commit_sha=c["commit_sha"],
            comparison_sha256=c["comparison_sha256"],changes=changes)])
        self.assertTrue(self.store.finish_scope_evidence(req,self.policy,projects={"demo"},observation=o))
        self.assertEqual(self.store.latest(self.policy)["scope_evidence"]["state"],"observed")

    def test_native_details_skip_rerun_and_goal_waits_for_scope(self):
        before=self.prepare()
        self.assertEqual(self.lane(),"source")
        self.assertIsNone(self.claim("source",automatic=False))
        self.assertIsNone(self.claim("source",owner=-1))
        self.assertIsNone(self.claim("source",message=99999))
        self.assertIsNone(self.claim("test"))
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
        self.source_done()
        self.assertEqual(self.lane(),"scope")
        self.assertIsNone(self.claim("source"))
        self.assertIsNone(self.claim("test"))
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
        self.scope_done()
        self.assertIsNone(self.lane())
        m=self.store.latest(self.policy)
        self.assertEqual(readiness(m),"ready")
        self.assertFalse(m.get("test_evidence"))
        self.assertEqual(m["used_decisions"],before["used_decisions"])
        self.assertEqual(m["task_ledger"],before["task_ledger"])
        claimed=self.store.claim_goal_evaluation(self.policy)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["used_decisions"],before["used_decisions"]+1)
        self.assertTrue(self.store.finish_goal_evaluation(claimed["mission_id"],
            claimed["goal_evaluation"]["request"],self.policy,text=self.response(claimed)))

    def test_fallback_test_is_one_shot_and_gate_waits(self):
        self.prepare(native=False)
        self.source_done()
        self.assertEqual(self.lane(),"test")
        self.assertIsNone(self.claim("scope"))
        req=self.claim("test")
        self.assertEqual(req,self.tc)
        self.assertIsNone(self.claim("test"))
        self.assertTrue(self.store.finish_test_evidence(req,self.policy,projects={"demo"},
            observation=self._test_observation(req)))
        self.assertEqual(self.lane(),"scope")
        self.scope_done()
        self.assertIsNotNone(self.store.claim_goal_evaluation(self.policy))

    def test_interrupted_source_is_never_replayed(self):
        self.prepare()
        self.assertEqual(self.claim("source"),self.sc)
        self.store.recover_source_evidence()
        self.assertIsNone(self.lane())
        self.assertIsNone(self.claim("source"))
        self.assertIsNone(self.store.claim_goal_evaluation(self.policy))
        reopened=MissionStore(self.store.journal,clock=self.store.clock)
        self.assertEqual(reopened.latest(self.policy)["source_evidence"][0]["state"],"interrupted")

    def test_expiry_and_generation_fence_automatic_claim(self):
        m=self.prepare()
        self.assertIsNone(self.claim("source",policy=replace(self.policy,generation=self.policy.generation+1)))
        # The generation change invalidates the grant rather than renewing it.
        self.assertIsNone(self.lane())
        self.assertIsNone(self.claim("scope"))

    def test_without_optin_no_automatic_acquisition(self):
        self.prepare(optin=False)
        self.assertIsNone(self.lane())
        self.assertIsNone(self.claim("source"))
        self.assertIsNone(self.claim("scope"))

    def test_native_record_identity(self):
        cp=self._test_cp()
        e=dict(status="passed",preset="unittest",commit_sha=cp["commit_sha"],test_details={"fixture":True})
        o=dict(state="observed",commit_sha=cp["commit_sha"],local=e)
        with patch("mission_auto_evidence.test_checkpoint",return_value={**cp,"original_execution_sha256":digest(e)}), \
             patch("mission_auto_evidence.verification_history",return_value=[{"observations":[o]}]):
            self.assertEqual(native_test(self.m),e)
            o["commit_sha"]="f"*40
            self.assertIsNone(native_test(self.m))

    def test_auto_evidence_requires_auto_completion_on_create(self):
        request=MissionRequest("demo",60,10,4,4,"Build library",("Works",))
        with self.assertRaisesRegex(MissionRejected,"evidence_requires_auto_completion"):
            self.store.create(request,owner_user_id=self.m["owner_user_id"],message_id=99999,
                policy=self.policy,auto_evidence=True)
