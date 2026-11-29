import copy
import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from mission_continuation import digest
from mission_goal_evaluation import build_contract, parse_evaluation, GoalEvaluationError
from mission_source_evidence import (git_blob,text_record,observe,valid_observation,
    checkpoint,text_path,status,MAX_FILE_BYTES)
from mission_state import MissionStore
import test_mission_goal_state as fixture


RAW=b"def add(a,b):\n    return a+b\n"
BLOB=git_blob(RAW)
FILE=dict(path="engine.py",git_blob_sha=BLOB)


class SourceEvidenceTests(unittest.TestCase):
    setUp=fixture.GoalStateTests.setUp
    arm=fixture.GoalStateTests.arm
    response=fixture.GoalStateTests.response

    def prepare(self):
        m=self.store.latest(self.policy)
        c=build_contract(m)
        cp=dict(schema_version=1,mission_id=m["mission_id"],generation=m["generation"],
            repository=m["repository"],branch=m["integration_branch"],task_no=3,
            work_id=m["task_ledger"][-1]["work_id"],event_id=m["task_ledger"][-1]["event_id"],
            commit_sha=m["integration"]["head_sha"],commit_tree="2"*40,
            parent_sha=m["task_ledger"][-1]["base_sha"],snapshot_sha256="a"*64,
            manifest_sha256=c["manifest_sha256"],intent_sha256=c["intent_sha256"],paths=[FILE])
        return cp

    def observation(self,cp):
        return dict(schema_version=1,request_sha256=digest(cp),commit_sha=cp["commit_sha"],
                    total_bytes=len(RAW),files=[text_record(FILE["path"],BLOB,RAW)])

    def claim(self,**kw):
        return self.store.claim_source_evidence(self.m["mission_id"],
            owner_user_id=kw.get("owner",self.m["owner_user_id"]),message_id=kw.get("message",98799),
            policy=self.policy,projects=kw.get("projects",{"demo"}))

    def test_store_preserves_history_and_changes_contract_only_after_observation(self):
        self.assertTrue(self.arm())
        m=self.store.claim_goal_evaluation(self.policy)
        prior=self.response(m)
        self.assertTrue(self.store.finish_goal_evaluation(m["mission_id"],m["goal_evaluation"]["request"],
            self.policy,text=prior))
        old=self.store.latest(self.policy)
        cp=self.prepare()
        # Test the storage and cognition path with a fixed, independently
        # tested checkpoint projection; no actual GitHub call.
        with patch("mission_source_evidence.checkpoint",return_value=cp):
            self.assertIsNone(self.claim(owner=-1))
            self.assertIsNone(self.claim(projects=set()))
            self.assertEqual(self.claim(),cp)
            self.assertIsNone(self.claim(message=98800))
            self.assertEqual(build_contract(self.store.latest(self.policy)),build_contract(old))
            self.assertTrue(self.store.finish_source_evidence(cp,self.policy,projects={"demo"},
                observation=self.observation(cp)))
            after=self.store.latest(self.policy)
            self.assertEqual(after["goal_evaluation"],old["goal_evaluation"])
            self.assertEqual(after["used_decisions"],old["used_decisions"])
            self.assertEqual(after["task_ledger"],old["task_ledger"])
            c=build_contract(after)
            self.assertEqual(c["manifest_sha256"],build_contract(old)["manifest_sha256"])
            self.assertNotEqual(c["contract_sha256"],build_contract(old)["contract_sha256"])
            evidence=next(e for e in c["evidence"] if e["evidence_id"]=="F01")
            self.assertEqual(evidence["facts"]["content"],RAW.decode())
            self.assertEqual(evidence["state"],"observed")
            with self.assertRaises(GoalEvaluationError):
                parse_evaluation(prior,after)
            self.assertIn("Files: 1",status(after))
            reopened=MissionStore(self.store.journal,clock=self.store.clock)
            self.assertEqual(reopened.latest(self.policy)["source_evidence"],after["source_evidence"])
            self.assertIsNone(self.claim(message=98800))
            self.assertFalse(self.store.finish_source_evidence(cp,self.policy,projects={"demo"},
                observation=self.observation(cp)))

    def test_interrupted_and_invalid_generation_fail_closed(self):
        cp=self.prepare()
        with patch("mission_source_evidence.checkpoint",return_value=cp):
            self.assertEqual(self.claim(),cp)
            self.store.recover_source_evidence()
            self.assertEqual(self.store.latest(self.policy)["source_evidence"][0]["state"],"interrupted")
            self.assertIsNone(self.claim(message=98800))
            self.assertFalse(self.store.finish_source_evidence(cp,self.policy,projects={"demo"},
                observation=self.observation(cp)))

    def test_observation_rechecks_scope_and_generation(self):
        cp=self.prepare()
        with patch("mission_source_evidence.checkpoint",return_value=cp):
            self.assertEqual(self.claim(),cp)
            p=replace(self.policy,generation=self.policy.generation+1)
            self.assertTrue(self.store.finish_source_evidence(cp,p,projects={"demo"},observation=self.observation(cp)))
            m=self.store.latest(p)
            self.assertEqual(m["source_evidence"][0]["state"],"discarded")
            self.assertIsNone(m["source_evidence"][0]["observation"])

    def test_blob_hash_and_limits(self):
        cp=self.prepare()
        o=self.observation(cp)
        self.assertTrue(valid_observation(cp,o))
        bad=copy.deepcopy(o)
        bad["files"][0]["content"]+="x"
        self.assertFalse(valid_observation(cp,bad))
        bad=copy.deepcopy(o)
        bad["total_bytes"]+=1
        self.assertFalse(valid_observation(cp,bad))
        with self.assertRaises(ValueError):
            text_record("engine.py",BLOB,b"different")
        raw=b"a"*(MAX_FILE_BYTES+1)
        with self.assertRaises(ValueError):
            text_record("engine.py",git_blob(raw),raw)
        for path in ("../engine.py",".env","x/.git/a.py","auth_data.txt","private_key.txt","payload.bin"):
            self.assertFalse(text_path(path))

    def test_exact_tree_and_blob_observation(self):
        cp=self.prepare()
        identity=dict(sha=cp["commit_sha"],tree=cp["commit_tree"],parents=[cp["parent_sha"]])
        entry=dict(type="blob",mode="100644",sha=BLOB,size=len(RAW))
        with patch("mission_source_evidence.read_commit_identity",return_value=identity), \
             patch("mission_source_evidence._tree_entries",return_value={"engine.py":entry}), \
             patch("mission_source_evidence.read_blob",return_value=RAW) as reader:
            o,reason=observe(cp,permitted=lambda:True)
            self.assertEqual(reason,"")
            self.assertTrue(valid_observation(cp,o))
            reader.assert_called_once_with(cp["repository"],BLOB,permitted=unittest.mock.ANY)
        with patch("mission_source_evidence.read_commit_identity",return_value=identity), \
             patch("mission_source_evidence._tree_entries",return_value={"engine.py":{**entry,"mode":"120000"}}), \
             patch("mission_source_evidence.read_blob") as reader:
            self.assertEqual(observe(cp,permitted=lambda:True),(None,"tree_mismatch"))
            reader.assert_not_called()

    def test_checkpoint_requires_matching_artifact_and_snapshot(self):
        cp=self.prepare()
        snapshot=dict(mission_id=cp["mission_id"],generation=cp["generation"],
            repository=cp["repository"],branch=cp["branch"],task_no=cp["task_no"],
            work_id=cp["work_id"],event_id=cp["event_id"],commit_sha=cp["commit_sha"],
            commit_tree=cp["commit_tree"],parent_sha=cp["parent_sha"],
            required_artifacts=[dict(path=FILE["path"],recorded_blob=BLOB)])
        observation=dict(head_state="matched_at_both_reads",head_before=cp["commit_sha"],
            head_after=cp["commit_sha"],required_artifacts=[dict(path=FILE["path"],state="matches",
                git_blob_sha=BLOB,recorded_blob=BLOB)])
        m={**self.m,"project_snapshots":[dict(state="observed",request=snapshot,
            observation=observation,observation_sha256=digest(observation))]}
        with patch("mission_source_evidence.snapshot_candidate",return_value=snapshot), \
             patch("mission_manifest.build_manifest",return_value=dict(consistency="consistent",
                manifest_sha256=cp["manifest_sha256"],intent_sha256=cp["intent_sha256"])):
            self.assertEqual(checkpoint(m)["paths"],[FILE])
            observation["required_artifacts"][0]["git_blob_sha"]="f"*40
            m["project_snapshots"][0]["observation_sha256"]=digest(observation)
            self.assertIsNone(checkpoint(m))
