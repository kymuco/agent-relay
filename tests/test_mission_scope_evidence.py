"""Scope observations include transient changes, not merely the final diff."""
import copy
import unittest
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

from mission_continuation import digest
from mission_regression import compare_trees, GROUPS
from mission_scope_evidence import (checkpoint, observe, valid_observation, delta,
    current_bundle, claim_live, status)
from mission_goal_evaluation import build_contract
from mission_state import MissionStore
import test_mission_goal_state as fixture


def entry(path,sha,mode="100644"):
    return dict(path=path,sha=sha,type="blob",mode=mode)


A={"README.md":entry("README.md","a"*40)}
B={**A,"engine.py":entry("engine.py","b"*40),"transient.txt":entry("transient.txt","c"*40)}
C={**A,"engine.py":entry("engine.py","d"*40,"100755")}
D={**C,"test_engine.py":entry("test_engine.py","e"*40)}
TREES=[A,B,C,D]


def observations(cps):
    out=[]
    for i,cp in enumerate(cps):
        o=compare_trees(TREES[i],TREES[i+1])
        out.append(dict(state="observed",request=cp,observation=o,observation_sha256=digest(o)))
    return out


class ScopeEvidenceTests(unittest.TestCase):
    setUp=fixture.GoalStateTests.setUp

    def prepare(self,expired=True):
        m=self.store.latest(self.policy)
        cps=[r["request"] for r in m["regression_evidence"]]
        rows=observations(cps)
        source=dict(branch=cps[-1]["branch"],commit_sha=cps[-1]["commit_sha"],
                    paths=[dict(path="engine.py"),dict(path="test_engine.py")])
        manifest=build_contract(m)["manifest_sha256"]
        # Real scope projection and delta validation, with the older
        # synthetic regression/snapshot fixture replaced at its input boundary.
        fake={**m,"regression_evidence":rows}
        with patch("mission_scope_evidence.source_checkpoint",return_value=source), \
             patch("mission_scope_evidence.build_manifest",return_value=dict(
                 consistency="consistent",coverage="observed",manifest_sha256=manifest,
                 intent_sha256="a"*64)):
            cp=checkpoint(fake)
        self.assertIsNotNone(cp)
        self.cps=cps
        if expired:
            self.now=m["expires_at"]+1
            self.store.clock=lambda:self.now
            self.assertEqual(self.store.latest(self.policy)["status"],"expired")
        else:
            self.now=int(self.store.clock())
        for name,value in (("source_candidate",source),("checkpoint",cp)):
            p=patch("mission_scope_evidence."+name,return_value=value)
            p.start()
            self.addCleanup(p.stop)
        return cp

    def claim(self,owner=None,message=99301,projects=None,policy=None):
        return self.store.claim_scope_evidence(self.m["mission_id"],
            owner_user_id=self.m["owner_user_id"] if owner is None else owner,
            message_id=message,policy=self.policy if policy is None else policy,
            projects={"demo"} if projects is None else projects)

    def fetch(self,req,*,mismatch=False):
        identities={}
        trees={}
        for i,c in enumerate(self.cps):
            identities.setdefault(c["parent_sha"],dict(sha=c["parent_sha"],tree=c["parent_tree"],parents=[]))
            identities[c["commit_sha"]]=dict(sha=c["commit_sha"],tree=c["commit_tree"],parents=[c["parent_sha"]])
            trees[c["parent_tree"]]=TREES[i]
            trees[c["commit_tree"]]=TREES[i+1]
        if mismatch:
            trees[self.cps[-1]["commit_tree"]]=C
        with patch("mission_scope_evidence.read_commit_identity",side_effect=lambda repo,sha,**kw:identities[sha]), \
             patch("mission_scope_evidence._tree_entries",side_effect=lambda repo,sha,**kw:trees[sha]):
            return observe(req,permitted=lambda:True)

    def raw(self):
        with closing(self.store.journal._connect()) as db:
            return db.execute("SELECT grant_body,status,ended_at,end_reason FROM missions WHERE mission_id=?",
                              (self.m["mission_id"],)).fetchone()

    def test_expired_read_only_scope_enriches_contract_without_reactivation(self):
        self.prepare()
        before=self.store.latest(self.policy)
        original=self.raw()
        self.assertIsNone(self.claim(owner=-1))
        self.assertIsNone(self.claim(projects=set()))
        req=self.claim()
        self.assertIsNotNone(req)
        self.assertEqual(req["authority"]["mode"],"post_expiry_read_only")
        self.assertFalse(req["authority"]["local_execution"])
        self.assertTrue(claim_live(self.store.latest(self.policy),req,self.policy,self.now))
        self.assertIsNone(self.claim(message=99302))
        o,reason=self.fetch(req)
        self.assertEqual(reason,"")
        self.assertTrue(valid_observation(req,o))
        self.assertEqual(o["changed_paths"],["engine.py","test_engine.py","transient.txt"])
        self.assertEqual(o["outside_reference_paths"],["transient.txt"])
        self.assertEqual(o["total_changes"],5)
        self.assertEqual(o["commits"][1]["changes"][0]["after"][1],"100755")
        self.assertTrue(self.store.finish_scope_evidence(req,self.policy,projects={"demo"},observation=o))
        m=self.store.latest(self.policy)
        self.assertEqual(self.raw(),original)
        self.assertEqual(m["task_ledger"],before["task_ledger"])
        self.assertEqual(m["used_decisions"],before["used_decisions"])
        self.assertEqual(m["status"],"expired")
        self.assertIsNotNone(current_bundle(m))
        contract=build_contract(m)
        self.assertNotEqual(contract["contract_sha256"],build_contract(before)["contract_sha256"])
        q=next(e for e in contract["evidence"] if e["evidence_id"]=="Q01")
        self.assertEqual(q["facts"]["observation"],o)
        self.assertIn("Outside required artifacts: 1",status(m))
        reopened=MissionStore(self.store.journal,clock=self.store.clock)
        self.assertEqual(reopened.latest(self.policy)["scope_evidence"],m["scope_evidence"])
        self.assertEqual(self.store.autonomous_preview(self.policy,self.f.facts)["reason"],"grant_not_live")

    def test_observation_rejects_comparison_mismatch_and_missing_change(self):
        self.prepare()
        req=self.claim()
        self.assertEqual(self.fetch(req,mismatch=True),(None,"comparison_mismatch"))
        o,reason=self.fetch(req)
        self.assertEqual(reason,"")
        bad=copy.deepcopy(o)
        bad["commits"][0]["changes"].pop()
        self.assertFalse(valid_observation(req,bad))
        self.assertEqual(delta(A,D)[0]["path"],"engine.py")
        self.assertNotIn("transient.txt",[x["path"] for x in delta(A,D)])

    def test_deadline_and_generation_fence(self):
        self.prepare()
        req=self.claim()
        self.assertIsNotNone(req)
        self.now=req["authority"]["deadline"]
        self.assertFalse(claim_live(self.store.latest(self.policy),req,self.policy,self.now))
        o,reason=self.fetch(req)
        self.assertTrue(self.store.finish_scope_evidence(req,self.policy,projects={"demo"},observation=o))
        self.assertEqual(self.store.latest(self.policy)["scope_evidence"]["state"],"discarded")

    def test_active_claim_fences_at_original_expiry_and_no_replay(self):
        self.prepare(expired=False)
        req=self.claim()
        self.assertIsNotNone(req)
        self.assertEqual(req["authority"]["mode"],"active_read_only")
        self.assertLessEqual(req["authority"]["deadline"],self.m["expires_at"])
        self.store.recover_scope_evidence()
        self.assertEqual(self.store.latest(self.policy)["scope_evidence"]["state"],"interrupted")
        self.assertIsNone(self.claim(message=99302))

    def test_generation_change_and_revoked_rejected(self):
        self.prepare()
        self.assertIsNone(self.claim(policy=replace(self.policy,generation=self.policy.generation+1)))
        with closing(self.store.journal._connect()) as db,db:
            db.execute("UPDATE missions SET status='revoked',end_reason='owner_revoked' WHERE mission_id=?",
                       (self.m["mission_id"],))
        self.assertIsNone(self.claim())
