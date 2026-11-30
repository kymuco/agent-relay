"""Post-expiry assessment may finish only through a fresh manual completion claim."""
import copy
import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from mission_continuation import digest
from mission_completion import local_preview,observe_preview
from mission_goal_evaluation import build_contract,parse_evaluation
from mission_post_goal import make_request,SECONDS
from mission_finish import completion_report
from mission_state import MissionStore
import test_mission_finish as fixture


class PostGoalCompletionTests(unittest.TestCase):
    setUp=fixture.DurableCompletionTests.setUp
    claim=fixture.DurableCompletionTests.claim
    finish=fixture.DurableCompletionTests.finish
    grant_bytes=fixture.DurableCompletionTests.grant_bytes

    def prepare(self):
        # Reuse the existing normalized technical-gate fixture; real SQLite
        # completion claims, checks, and transaction writes are exercised.
        old=copy.deepcopy(self.m["goal_evaluation"])
        self.now=self.m["expires_at"]+10
        before=self.store.latest(self.policy)
        self.assertEqual(before["status"],"expired")
        sha=before["integration"]["head_sha"]
        source=dict(request=dict(commit_sha=sha),observation_sha256="a"*64,
            observation=dict(files=[dict(path="engine.py",content="def f(): return 1")]))
        test=dict(request=dict(commit_sha=sha,original_execution_sha256="b"*64),
            observation_sha256="c"*64,observation=dict(execution=dict(status="passed",tests_run=14)))
        scope=dict(request=dict(checkpoint=dict(commit_sha=sha,reference_paths=["engine.py"],
            reference_kind="required_artifact_paths_not_original_allowlist",budget_limits={},
            task_budget_used={}),authority=dict(used_decisions_at_claim=before["used_decisions"])),
            observation_sha256="d"*64,observation=dict(changed_paths=["engine.py"]))
        self.bundles=dict(source=source,tests=test,scope=scope)
        for module,value,alias in (("mission_source_evidence",source,"source_bundle"),
            ("mission_test_evidence",test,"test_bundle"),("mission_scope_evidence",scope,"scope_bundle")):
            for name in (module+".current_bundle","mission_post_goal."+alias):
                p=patch(name,return_value=value)
                p.start()
                self.addCleanup(p.stop)
        req,reason=make_request(before,self.policy,self.grant_bytes(),
            owner=before["owner_user_id"],message=99501,now=self.now)
        self.assertEqual(reason,"")
        self.assertIsNotNone(req)
        old.update(attempt_no=1,chat_id=before["chat_id"],message_id=99500,
            owner_user_id=before["owner_user_id"])
        self.m["goal_evaluation_history"]=[old]
        self.m["goal_retry_source"]=dict(mode="post_expiry",reason="contract_changed",
            authorized_at=self.now,chat_id=before["chat_id"],message_id=99501,
            previous_request_sha256=digest(old["request"]),new_request_sha256=digest(req),attempt_no=2)
        self.m["used_decisions"]+=1
        self.m["goal_evaluation_used_decisions"]=2
        self.m["goal_evaluation"]=dict(request=req,state="observed",claimed_at=self.now,
            ended_at=self.now+1,reason=None,evaluation=None)
        self.now+=1
        projection=self.store._with_cognition.side_effect
        def projected(db,row):
            m=projection(db,row)
            if m and m["mission_id"]==self.mid:
                for k in ("goal_evaluation_history","goal_retry_source"):
                    m[k]=copy.deepcopy(self.m[k])
                # The actual persisted row has test evidence; bundle retrieval
                # itself is mocked only at its validated boundary.
                m["test_evidence"]=[{"state":"observed"}]
            return m
        self.store._with_cognition.side_effect=projected
        m=self.store.latest(self.policy)
        c=build_contract(m)
        self.assertEqual(req["contract_sha256"],c["contract_sha256"])
        payload=dict(schema_version=1,manifest_sha256=c["manifest_sha256"],
            contract_sha256=c["contract_sha256"],criteria=[dict(criterion_id=x["criterion_id"],
            status="satisfied",reason="Synthetic fixture only",evidence_ids=["F01","V01","Q01"]) for x in c["criteria"]])
        self.m["goal_evaluation"]["evaluation"]=parse_evaluation(json.dumps(payload),m)
        return req

    def preview(self):
        return local_preview(self.store.latest(self.policy),self.policy,
            owner_user_id=self.m["owner_user_id"],idle=True,now=self.now,completion_only=True)

    def test_manual_completion_after_post_goal_deadline_preserves_authority(self):
        goal=self.prepare()
        original=self.grant_bytes()
        # The completed assessment is durable, not a live execution grant.
        self.now=goal["post_goal_authority"]["deadline"]+1
        p=self.preview()
        self.assertTrue(p["local_ready"])
        self.assertEqual(p["checks"]["post_goal_authority_and_evidence"],"pass")
        remote=observe_preview(p,current=self.preview,permitted=lambda:True,
            clock=lambda:self.now,reader=lambda *a,**k:p["identity"]["head_sha"])
        self.assertTrue(remote["technical_ready"])
        self.assertFalse(remote["formal_finish_authorized"])
        self.assertIsNone(self.store.claim_completion(self.policy,idle=True,mode="automatic"))
        self.assertIsNone(self.claim(owner=-1))
        req=self.claim()
        self.assertIsNotNone(req)
        self.assertEqual(req["source_status"],"expired")
        self.assertTrue(self.store.completion_claim_live(req,self.policy,idle=True))
        self.assertEqual(self.finish(req)["state"],"completed")
        m=self.store.latest(self.policy)
        r=m["completion"]
        self.assertEqual(m["status"],"completed")
        self.assertEqual(r["previous_status"],"expired")
        self.assertEqual(r["post_goal_assessment"]["authority"],goal["post_goal_authority"])
        self.assertEqual(r["post_goal_assessment"]["previous_attempt"],self.m["goal_evaluation_history"][0])
        self.assertEqual(r["post_goal_assessment"]["identity"]["evidence_bundles"],goal["post_goal_authority"]["evidence_bundles"])
        self.assertEqual(r["budget"]["used_decisions"],self.m["used_decisions"])
        self.assertFalse(r["execution_authorized"])
        self.assertFalse(r["merge_authorized"])
        self.assertEqual(self.grant_bytes(),original)
        self.assertIn("Assessment authority: post_expiry_goal_only",completion_report(m))
        reopened=MissionStore(self.store.journal,clock=lambda:self.now)
        self.assertEqual(reopened.latest(self.policy)["completion"],r)
        self.assertIsNone(self.claim(message=99502))

    def test_missing_or_changed_bundle_blocks_completion(self):
        self.prepare()
        with patch("mission_post_goal.scope_bundle",return_value=None):
            self.assertFalse(self.preview()["local_ready"])
            self.assertIsNone(self.claim())
        req=self.claim()
        self.assertIsNotNone(req)
        with patch("mission_post_goal.test_bundle",return_value={**self.bundles["tests"],"observation_sha256":"f"*64}):
            self.assertEqual(self.finish(req)["reason"],"grant_or_checkpoint_changed")
        self.assertEqual(self.store.latest(self.policy)["status"],"expired")

    def test_assessment_outside_authorized_window_blocks(self):
        goal=self.prepare()
        self.now=goal["post_goal_authority"]["deadline"]+1
        self.m["goal_evaluation"]["ended_at"]=goal["post_goal_authority"]["deadline"]
        self.assertFalse(self.preview()["local_ready"])
        self.assertIsNone(self.claim())

    def test_partial_assessment_blocks_even_with_valid_evidence(self):
        self.prepare()
        m=self.store.latest(self.policy)
        r=m["goal_evaluation"]["evaluation"]
        payload={k:copy.deepcopy(r[k]) for k in ("schema_version","manifest_sha256","contract_sha256","criteria")}
        payload["criteria"][0]["status"]="partial"
        self.m["goal_evaluation"]["evaluation"]=parse_evaluation(json.dumps(payload),m)
        p=self.preview()
        self.assertEqual(p["checks"]["all_criteria_satisfied"],"blocked")
        self.assertIsNone(self.claim())

    def test_remote_mismatch_and_generation_change_leave_expired(self):
        self.prepare()
        req=self.claim()
        self.assertEqual(self.finish(req,head="f"*40)["reason"],"remote_head_mismatch")
        req=self.claim(message=99502)
        self.assertIsNotNone(req)
        p=replace(self.policy,generation=self.policy.generation+1)
        self.assertEqual(self.finish(req,policy=p)["reason"],"grant_or_checkpoint_changed")
        self.assertEqual(self.store.latest(p)["status"],"expired")
