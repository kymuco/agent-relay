"""SEC-02f5d1: private goal contract, unchanged completion gate."""
from copy import deepcopy
from dataclasses import replace
import json
from unittest import TestCase
from unittest.mock import patch

from mission_continuation import digest
from mission_goal_evaluation import GoalEvaluationError, parse_evaluation
from mission_remote_goal import _build, read_contract, candidate, parse, prompt
from mission_source_evidence import text_record
import test_mission_remote_evidence as fixture


class RemoteGoalTests(TestCase):
    def setUp(self):
        f=fixture.RemoteEvidenceTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.f=f
        self.m=f.m
        self.cp=f.derive()
        self.m["integration"]={**(self.m.get("integration") or {}),
            "base_ref":"refs/heads/main","initial_base_sha":f.b.grant.base_sha,
            "base_tree":f.b.base_tree}
        self.assertIsNotNone(self.cp)
        s=self.cp["source_request"]
        source=dict(schema_version=1,request_sha256=digest(s),commit_sha=f.final,
            total_bytes=len(f.raw),files=[text_record("a.py",f.blob,f.raw)])
        self.obs=dict(checkpoint_sha256=self.cp["checkpoint_sha256"],source=source,
            ci=self.cp["ci"],execution_authorized=False,semantic_certification=False)
        self.base=dict(schema_version=1,mission_id=s["mission_id"],generation=s["generation"],
            repository=s["repository"],branch=s["branch"],head_sha=s["commit_sha"],
            manifest_sha256="d"*64,intent_sha256=s["intent_sha256"],goal="Implement boundary check",
            criteria=[dict(criterion_id="C01",text="Handle boundary input",text_sha256=digest("Handle boundary input"))],
            evidence=[dict(evidence_id="T01.review",kind="cognition_decision",state="observed",
                source="host_cognition_ledger",facts={},record_sha256="e"*64)],
            statuses=["satisfied","partial","unsatisfied","unknown"],max_evidence_refs=12,
            max_reason_chars=800,execution_authorized=False,formal_finish_authorized=False)
        self.base["contract_sha256"]=digest(self.base)
        self.row=dict(state="observed",request=self.cp,observation=self.obs,observation_sha256=digest(self.obs))
        self.m["task_ledger"][0]["review"]={"decision":{"action":"propose_finish"}}
        self.m["used_decisions"]=2
        self.policy=f.f.policy
        self.projects={self.m["project"]:(s["repository"],self.cp["repository_id"])}
        for target,value in [
            ("build_contract",self.base),
            ("_verified_history",self.m["task_ledger"]),
            ("read",self.row),
            ("read_checkpoint",self.cp),
        ]:
            p=patch("mission_remote_goal."+target,return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def contract(self):
        c=read_contract(None,self.m)
        self.assertIsNotNone(c)
        return c

    def response(self,c,refs,status="satisfied"):
        return json.dumps(dict(schema_version=1,manifest_sha256=c["manifest_sha256"],
            contract_sha256=c["contract_sha256"],criteria=[dict(criterion_id="C01",
                status=status,reason="Bounded evidence assessment",evidence_ids=refs)]))

    def test_source_scope_ci_bound_to_current_manifest(self):
        c=self.contract()
        self.assertEqual(c["manifest_sha256"],"d"*64)
        self.assertEqual(c["remote_basis"]["acquisition_manifest_sha256"],"b"*64)
        self.assertEqual(c["remote_evidence_ids"],["RF01","RQ01","RV01","RG01"])
        by_id={e["evidence_id"]:e for e in c["evidence"]}
        self.assertEqual(by_id["RF01"]["facts"]["content"],self.f.raw.decode())
        self.assertEqual(by_id["RQ01"]["facts"]["allowed_paths"],["a.py"])
        self.assertFalse(by_id["RV01"]["facts"]["structured_test_results"])
        self.assertEqual(by_id["RG01"]["facts"]["verified_complete_parents"],[self.f.b.grant.base_sha])
        self.assertFalse(by_id["RG01"]["facts"]["merge_authorized"])
        self.assertFalse(by_id["RG01"]["facts"]["current_base_ref_observed"])
        self.assertFalse(by_id["RG01"]["facts"]["external_activity_excluded"])
        self.assertFalse(c["formal_finish_authorized"])
        self.assertFalse(c["execution_authorized"])
        self.assertNotIn("remote_basis",self.base)
        self.assertIn("untrusted DATA",prompt(self.m,c))
        self.assertIn("not structured test output",prompt(self.m,c))

    def test_pa01d2_base_and_head_are_distinct_observed_evidence(self):
        legacy=self.contract()
        from mission_remote_evidence import observe,valid_observation
        with (patch("mission_remote_evidence.observe_source",return_value=(self.obs["source"],"")),
              patch("mission_remote_evidence.read_blob",return_value=b"old\n") as read):
            obs,reason=observe(self.cp,permitted=lambda:True,enabled=True,comparative=True)
        self.assertEqual(reason,"")
        self.assertTrue(valid_observation(self.cp,obs))
        read.assert_called_once_with(self.cp["source_request"]["repository"],self.f.old,
                                     permitted=read.call_args.kwargs["permitted"])
        c=_build(self.m,self.cp,obs)
        self.assertIsNotNone(c)
        self.assertNotEqual(c["contract_sha256"],legacy["contract_sha256"])
        by_id={e["evidence_id"]:e for e in c["evidence"]}
        self.assertEqual(by_id["RB01"]["facts"]["content"],"old\n")
        self.assertEqual(by_id["RB01"]["facts"]["commit_sha"],self.cp["source_request"]["parent_sha"])
        self.assertEqual(by_id["RF01"]["facts"]["commit_sha"],self.f.final)
        self.assertIn("Compare matching paths",prompt(self.m,c))
        self.assertFalse(by_id["RV01"]["facts"]["structured_test_results"])
        self.assertTrue(parse(self.response(c,["RB01","RF01","RQ01","RV01"]),c)["all_satisfied"])
        self.assertEqual(self.contract(),legacy)
        for field,value in (("base_sha","f"*40),("total_bytes",99),("files",[])):
            bad=deepcopy(obs)
            bad["base_source"][field]=value
            self.assertFalse(valid_observation(self.cp,bad))
            self.assertIsNone(_build(self.m,self.cp,bad))
        bad=deepcopy(obs)
        bad["base_source"]["files"][0]["content"]="different"
        self.assertFalse(valid_observation(self.cp,bad))

    def test_pa01d2_wrong_old_blob_or_revocation_blocks_comparative_acquisition(self):
        from mission_remote_evidence import observe
        with (patch("mission_remote_evidence.observe_source",return_value=(self.obs["source"],"")),
              patch("mission_remote_evidence.read_blob",return_value=b"wrong")):
            self.assertEqual(observe(self.cp,permitted=lambda:True,enabled=True,comparative=True),
                             (None,"blob_invalid"))
        states=iter([True,False])
        with (patch("mission_remote_evidence.observe_source",return_value=(self.obs["source"],"")),
              patch("mission_remote_evidence.read_blob") as read):
            self.assertEqual(observe(self.cp,permitted=lambda:next(states),enabled=True,comparative=True),
                             (None,"grant_or_checkpoint_changed"))
            read.assert_not_called()

    def test_model_assessment_requires_remote_refs_and_never_authorizes(self):
        c=self.contract()
        out=parse(self.response(c,["RF01","RQ01"]),c)
        self.assertTrue(out["all_satisfied"])
        self.assertTrue(out["assessment_only"])
        self.assertFalse(out["formal_finish_authorized"])
        self.assertFalse(out["execution_authorized"])
        with self.assertRaisesRegex(GoalEvaluationError,"remote_evidence_required"):
            parse(self.response(c,["T01.review"]),c)
        with self.assertRaisesRegex(GoalEvaluationError,"evidence_identity"):
            parse(self.response(c,["invented"]),c)
        self.assertFalse(parse(self.response(c,[],"unknown"),c)["all_satisfied"])

    def test_stale_or_mutated_checkpoint_and_source_denied(self):
        c=self.contract()
        self.obs["source"]["files"][0]["content"]+="x"
        self.assertIsNone(read_contract(None,self.m))
        self.obs["source"]["files"][0]["content"]=self.f.raw.decode()
        changed=deepcopy(self.cp)
        changed["repository_id"]+=1
        with patch("mission_remote_goal.read_checkpoint",return_value=changed):
            self.assertIsNone(read_contract(None,self.m))
        bad=deepcopy(c)
        bad["evidence"][0]["facts"]["injected"]=True
        with self.assertRaisesRegex(GoalEvaluationError,"contract_unavailable"):
            parse(self.response(c,["RF01"]),bad)
        self.base["manifest_sha256"]="a"*64
        new=self.contract()
        with self.assertRaisesRegex(GoalEvaluationError,"contract_mismatch"):
            parse(self.response(c,["RF01"]),new)

    def test_live_candidate_original_grant_budget_and_route_only(self):
        now=self.m["created_at"]+1
        v=candidate(None,self.m,self.policy,self.projects,now)
        self.assertIsNotNone(v)
        req,c=v
        self.assertEqual(req["remote_basis_sha256"],digest(c["remote_basis"]))
        self.assertEqual(req["used_decisions_before"],2)
        self.assertFalse(req["formal_finish_authorized"])
        self.assertIsNone(candidate(None,self.m,self.policy,{},now))
        self.assertIsNone(candidate(None,self.m,replace(self.policy,dynamic_origins=frozenset()),self.projects,now))
        self.assertIsNone(candidate(None,self.m,self.policy,self.projects,self.m["expires_at"]))
        self.assertIsNone(candidate(None,{**self.m,"used_decisions":self.m["max_decisions"]},self.policy,self.projects,now))

    def test_no_remote_read_contract_without_review_or_with_legacy_evidence(self):
        self.m["task_ledger"][0]["review"]["decision"]["action"]="wait"
        self.assertIsNone(read_contract(None,self.m))
        self.m["task_ledger"][0]["review"]["decision"]["action"]="propose_finish"
        self.m["test_evidence"]=[{"state":"observed"}]
        self.assertIsNone(read_contract(None,self.m))

    def test_legacy_parser_does_not_require_remote_ids(self):
        with patch("mission_goal_evaluation.build_contract",return_value=self.base):
            out=parse_evaluation(self.response(self.base,["T01.review"]),self.m)
        self.assertTrue(out["all_satisfied"])
        self.assertFalse(out["formal_finish_authorized"])


    def lane_fixture(self):
        from contextlib import closing
        from mission_remote_goal_state import RemoteGoal,summary
        store=self.f.f.store
        lane=RemoteGoal(store)
        baseline=store.latest(self.policy)["used_decisions"]
        # Only synthetic evidence/history is supplied by the fixture. The
        # actual one-shot journal and decision debit projection are real.
        def current(db,unused):
            m={**self.m}
            row=summary(db,self.m["mission_id"])
            if row:
                m["remote_goal"]=row
                m["used_decisions"]+=row["decision_debits"]
            return m
        return store,lane,baseline,current

    def test_sec02f5d2_one_shot_claim_and_revalidation(self):
        from contextlib import closing
        from mission_remote_goal_state import read,summary
        store,lane,baseline,current=self.lane_fixture()
        c=self.contract()
        with patch.object(store,"_with_cognition",side_effect=current):
            self.assertIsNone(lane.claim(self.policy,{}))
            req=lane.claim(self.policy,self.projects)
            self.assertIsNotNone(req)
            self.assertEqual(req["used_decisions_before"],2)
            self.assertIsNone(lane.claim(self.policy,self.projects))
            p=lane.prompt_for(req,self.policy,self.projects)
            self.assertIn("RF01",p)
            self.assertIn("a+b",p)
            self.assertIsNone(lane.prompt_for(req,self.policy,{}))
            self.assertTrue(lane.finish(req,self.policy,self.projects,
                text=self.response(c,["RF01","RQ01"]),permitted=True))
            self.assertIsNone(lane.prompt_for(req,self.policy,self.projects))
            self.assertFalse(lane.finish(req,self.policy,self.projects,permitted=True))
            self.assertIsNone(lane.claim(self.policy,self.projects))
        real=store.latest(self.policy)
        self.assertEqual(real["used_decisions"],baseline+1)
        self.assertEqual(real["status"],"active")
        self.assertNotIn("goal_evaluation",real)
        self.assertFalse(real["remote_goal"]["formal_finish_authorized"])
        with closing(store.journal._connect()) as db:
            r=read(db,self.m["mission_id"])
            self.assertTrue(r["evaluation"]["all_satisfied"])
            self.assertEqual(r["state"],"observed")
            safe=summary(db,self.m["mission_id"])
            self.assertEqual(safe["criteria"],[{"criterion_id":"C01","status":"satisfied"}])
            self.assertNotIn("evaluation",safe)
            self.assertNotIn("source_files",safe)

    def test_sec02f5d2_restart_never_replays(self):
        from contextlib import closing
        from mission_remote_goal_state import RemoteGoal,read
        store,lane,baseline,current=self.lane_fixture()
        with patch.object(store,"_with_cognition",side_effect=current):
            req=lane.claim(self.policy,self.projects)
            self.assertIsNotNone(req)
            self.assertEqual(RemoteGoal(store).recover(),1)
            self.assertIsNone(lane.prompt_for(req,self.policy,self.projects))
            self.assertIsNone(lane.claim(self.policy,self.projects))
            self.assertFalse(lane.finish(req,self.policy,self.projects,permitted=True))
        self.assertEqual(store.latest(self.policy)["used_decisions"],baseline+1)
        with closing(store.journal._connect()) as db:
            self.assertEqual(read(db,self.m["mission_id"])["state"],"interrupted")

    def test_sec02f5d2_revocation_and_changed_contract_discard(self):
        from contextlib import closing
        from mission_remote_goal_state import read
        store,lane,_,current=self.lane_fixture()
        c=self.contract()
        with patch.object(store,"_with_cognition",side_effect=current):
            req=lane.claim(self.policy,self.projects)
            self.assertIsNotNone(req)
            revoked=replace(self.policy,dynamic_origins=frozenset())
            self.assertIsNone(lane.prompt_for(req,revoked,self.projects))
            self.base["manifest_sha256"]="9"*64
            self.assertIsNone(lane.prompt_for(req,self.policy,self.projects))
            self.assertTrue(lane.finish(req,self.policy,self.projects,
                text=self.response(c,["RF01"]),permitted=True))
        with closing(store.journal._connect()) as db:
            r=read(db,self.m["mission_id"])
            self.assertEqual(r["state"],"discarded")
            self.assertIsNone(r["evaluation"])

    def test_sec02f5d2_invalid_assessment_consumes_attempt(self):
        from contextlib import closing
        from mission_remote_goal_state import read
        store,lane,_,current=self.lane_fixture()
        c=self.contract()
        with patch.object(store,"_with_cognition",side_effect=current):
            req=lane.claim(self.policy,self.projects)
            self.assertIsNotNone(req)
            self.assertTrue(lane.finish(req,self.policy,self.projects,
                text=self.response(c,["T01.review"]),permitted=True))
            self.assertIsNone(lane.claim(self.policy,self.projects))
        with closing(store.journal._connect()) as db:
            r=read(db,self.m["mission_id"])
            self.assertEqual((r["state"],r["reason"]),("failed","remote_evidence_required"))
            self.assertIsNone(r["evaluation"])


    def test_sec02f5e1_completion_requires_exact_observed_assessment_and_live_route(self):
        from contextlib import closing
        from mission_remote_completion import preview
        store,lane,_,current=self.lane_fixture()
        c=self.contract()
        now=self.m["created_at"]+2
        manifest=dict(manifest_sha256=c["manifest_sha256"],consistency="consistent",
                      coverage="observed",conflicts=[],gaps=[])
        with (
            patch.object(store,"_with_cognition",side_effect=current),
            patch("mission_remote_completion.build_manifest",return_value=manifest),
            patch("mission_remote_completion.read_acquisition",return_value=self.row),
        ):
            req=lane.claim(self.policy,self.projects)
            self.assertIsNotNone(req)
            self.assertTrue(lane.finish(req,self.policy,self.projects,
                text=self.response(c,["RF01","RQ01"]),permitted=True))
            with closing(store.journal._connect()) as db:
                m=current(db,None)
                m["integration"]={**self.m["integration"],"base_tree":"c"*40}
                args=dict(owner=m["owner_user_id"],mode="automatic",idle=True,now=now,projects=self.projects)
                p=preview(db,m,self.policy,**args)
                self.assertIsNotNone(p)
                self.assertFalse(p["checks"]["formal_finish_authority"]=="pass")
                self.assertEqual(p["identity"]["head_sha"],c["head_sha"])
                self.assertIsNone(preview(db,m,self.policy,**{**args,"projects":{}}))
                self.assertIsNone(preview(db,m,self.policy,**{**args,"mode":"manual"}))
                self.assertIsNone(preview(db,m,self.policy,**{**args,"idle":False}))
                self.assertIsNone(preview(db,m,replace(self.policy,dynamic_origins=frozenset()),**args))
                self.assertIsNone(preview(db,m,self.policy,**{**args,"now":m["expires_at"]}))
                self.base["manifest_sha256"]="1"*64
                self.assertIsNone(preview(db,m,self.policy,**args))

    def test_sec02f5e1_completion_head_checks_repository_and_exact_trees(self):
        from github_gateway_read import GitHubReadAdapter,SCOPE
        adapter=GitHubReadAdapter("x"*32)
        ident=dict(repository="owner/repo",branch="agentrelay/bot-5/fixture",
                   head_sha="a"*40,remote_goal=dict(repository_id=55,base_sha="b"*40,
                   base_tree="c"*40,head_tree="d"*40))
        def commit(sha,tree):
            return {"__typename":"Commit","oid":sha,"tree":{"oid":tree}}
        repo=dict(databaseId=55,nameWithOwner="owner/repo",id="R_fixture",
                  defaultBranchRef={"name":"main"},base=commit("b"*40,"c"*40),
                  ref=dict(id="REF_fixture",name=ident["branch"],prefix="refs/heads/",
                           target=commit("a"*40,"d"*40)))
        with patch.object(adapter,"_query",return_value={"repository":repo}) as query:
            self.assertEqual(adapter.completion_head(ident,permitted=lambda:True),"a"*40)
            self.assertEqual(query.call_args.args[0],SCOPE)
            self.assertEqual(query.call_count,1)
            self.assertIsNone(adapter.completion_head(ident,permitted=lambda:False))
            self.assertEqual(query.call_count,1)
            repo["databaseId"]=56
            self.assertIsNone(adapter.completion_head(ident,permitted=lambda:True))
            repo["databaseId"]=55
            repo["ref"]["target"]["tree"]["oid"]="e"*40
            self.assertIsNone(adapter.completion_head(ident,permitted=lambda:True))
            repo["ref"]["target"]=commit("f"*40,"e"*40)
            self.assertEqual(adapter.completion_head(ident,permitted=lambda:True),"f"*40)
            states=iter([True,False])
            self.assertIsNone(adapter.completion_head(ident,permitted=lambda:next(states)))

    def test_cr072_exact_v1_partial_reassessment_one_new_debit(self):
        from contextlib import closing
        from mission_remote_goal import candidate as original_candidate
        from mission_remote_goal_state import read,summary,_read_attempt
        store,lane,baseline,current=self.lane_fixture()
        v1=read_contract(None,self.m,version=1)
        v2=self.contract()
        self.assertNotEqual(v1["contract_sha256"],v2["contract_sha256"])
        with patch.object(store,"_with_cognition",side_effect=current):
            with patch("mission_remote_goal_state.candidate",
                       side_effect=lambda *a,**kw:original_candidate(*a,**{**kw,"version":1})):
                first=lane.claim(self.policy,self.projects)
            self.assertTrue(lane.finish(first,self.policy,self.projects,
                text=self.response(v1,["RF01"],"partial"),permitted=True))
            second=lane.claim(self.policy,self.projects)
            self.assertIsNotNone(second)
            self.assertEqual(second["used_decisions_before"],first["used_decisions_before"]+1)
            self.assertEqual(second["contract_sha256"],v2["contract_sha256"])
            self.assertIsNone(lane.claim(self.policy,self.projects))
            self.assertTrue(lane.finish(second,self.policy,self.projects,
                text=self.response(v2,["RG01"],"partial"),permitted=True))
            self.assertIsNone(lane.claim(self.policy,self.projects))
        with closing(store.journal._connect()) as db:
            prior=_read_attempt(db,self.m["mission_id"],history=True)
            self.assertEqual(prior["request"],first)
            self.assertEqual(prior["evaluation"]["criteria"][0]["status"],"partial")
            self.assertEqual(read(db,self.m["mission_id"])["request"],second)
            self.assertEqual(summary(db,self.m["mission_id"])["decision_debits"],2)
        self.assertEqual(store.latest(self.policy)["used_decisions"],baseline+2)

    def test_cr072_v2_partial_not_retried(self):
        store,lane,_,current=self.lane_fixture()
        c=self.contract()
        with patch.object(store,"_with_cognition",side_effect=current):
            req=lane.claim(self.policy,self.projects)
            self.assertTrue(lane.finish(req,self.policy,self.projects,
                text=self.response(c,["RG01"],"partial"),permitted=True))
            self.assertIsNone(lane.claim(self.policy,self.projects))

    def test_cr072_base_ref_must_still_match_pinned_commit(self):
        from github_gateway_read import GitHubReadAdapter,COMPLETION_SCOPE
        adapter=GitHubReadAdapter("x"*32)
        ident=dict(repository="owner/repo",branch="agentrelay/bot-5/fixture",
            head_sha="a"*40,remote_goal=dict(repository_id=55,base_sha="b"*40,
            base_tree="c"*40,head_tree="d"*40,base_ref="refs/heads/main"))
        def commit(sha,tree):
            return {"__typename":"Commit","oid":sha,"tree":{"oid":tree}}
        repo=dict(databaseId=55,nameWithOwner="owner/repo",id="R_fixture",
            defaultBranchRef={"name":"main"},base=commit("b"*40,"c"*40),
            ref=dict(id="REF_fixture",name=ident["branch"],prefix="refs/heads/",
                     target=commit("a"*40,"d"*40)),
            pinnedRef=dict(id="REF_main",name="main",prefix="refs/heads/",
                           target=commit("b"*40,"c"*40)))
        with patch.object(adapter,"_query",return_value={"repository":repo}) as query:
            self.assertEqual(adapter.completion_head(ident,permitted=lambda:True),"a"*40)
            self.assertEqual(query.call_args.args[0],COMPLETION_SCOPE)
            self.assertEqual(query.call_args.args[1]["baseRef"],"refs/heads/main")
            repo["pinnedRef"]["target"]=commit("f"*40,"c"*40)
            self.assertIsNone(adapter.completion_head(ident,permitted=lambda:True))
            repo.pop("pinnedRef")
            self.assertIsNone(adapter.completion_head(ident,permitted=lambda:True))

    def test_cr072_diagnostic_does_not_publish_model_reason(self):
        store,lane,_,current=self.lane_fixture()
        c=self.contract()
        with patch.object(store,"_with_cognition",side_effect=current):
            req=lane.claim(self.policy,self.projects)
            self.assertTrue(lane.finish(req,self.policy,self.projects,
                text=self.response(c,["RG01"],"partial"),permitted=True))
        m=store.latest(self.policy)
        owner=m["owner_user_id"]
        reply=lane.criterion_status(m,owner,"C01")
        self.assertIn("C01 · partial",reply)
        self.assertIn("Evidence: RG01",reply)
        self.assertNotIn("Bounded evidence assessment",reply)
        self.assertIn("criterion unavailable",lane.criterion_status(m,owner+1,"C01"))
