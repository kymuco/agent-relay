"""One-hop chain pilot: real local ledgers and MissionStore, controlled remote evidence."""
from contextlib import closing
from copy import deepcopy
from unittest.mock import patch
import unittest

from collaboration_dynamic_chain import ci_observation,valid_chain
from collaboration_dynamic_native import DynamicNative,tick as native_tick
from collaboration_protocol import new_id,decode,manifest_digest,ProtocolError
from collaboration_commitments import objective
from collaboration_commitment_negotiation import read_message
from mission_continuation import digest
from mission_admission import AdmissionFacts
from test_collaboration_dynamic_evidence import descriptor,PARENT,PARENT_TREE,HEAD,TREE
from test_collaboration_natural import REPO
import test_collaboration_dynamic_review as review
import test_collaboration_dynamic_native as native

CHAIN=dict(base=dict(ref="refs/heads/main",sha=PARENT),base_tree=PARENT_TREE,
           ci=dict(workflow_id=7,path=".github/workflows/tests.yml",job="unit"))
BRANCH="agentrelay/bot-42/mission-"+"a"*32


class ChainTests(unittest.TestCase):
    node=review.ReviewTests.node
    tick=review.ReviewTests.tick
    accept=review.ReviewTests.accept
    view=review.ReviewTests.view
    setup_bridge=review.ReviewTests.setup_bridge
    offer_dev=review.ReviewTests.offer_dev
    accepted=review.ReviewTests.accepted
    enable=review.ReviewTests.enable
    step=review.ReviewTests.step
    latest=review.ReviewTests.latest
    rows=review.ReviewTests.rows
    report_tick=review.ReviewTests.report_tick
    setup_review=review.ReviewTests.setup_review
    review_tick=review.ReviewTests.review_tick
    review_row=review.ReviewTests.review_row

    def setUp(self):
        review.ReviewTests.setUp(self)
        for n in (self.a,self.b):
            n.close(self.m["id"],42)
        self.m={**self.m,"id":new_id(),"paths":["a.py","b.py"],"chain":deepcopy(CHAIN)}
        for n in (self.a,self.b):
            n.register(self.m,[1,2],8,owner=42,generation=self.gen)
        self.ci_run=dict(id=11,run_attempt=1,workflow_id=7,head_sha=HEAD,event="push",
            status="completed",conclusion="success",path=CHAIN["ci"]["path"],repository={"id":99},
            head_repository={"id":99},head_branch=BRANCH)
        self.job=dict(id=12,run_id=11,run_attempt=1,head_sha=HEAD,name="unit",status="completed",conclusion="success")
        self.ci_reads=0

    def configure_ci(self,n):
        original=n.request
        def request(path,body=None):
            if "/actions/" not in path:
                return original(path,body)
            self.assertIsNone(body)
            self.ci_reads+=1
            if "/workflows/7/runs?" in path:
                self.assertIn("head_sha="+HEAD,path)
                return {"total_count":1,"workflow_runs":[deepcopy(self.ci_run)]},""
            if "/runs/11/attempts/1/jobs?" in path:
                return {"total_count":1,"jobs":[deepcopy(self.job)]},""
            raise AssertionError(path)
        n.request=request

    def completed_root(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        self.step()
        m=self.latest()
        self.assertEqual(m["shared_origin"]["base"],CHAIN["base"])
        self.assertEqual(m["shared_origin"]["dynamic"]["base_tree"],PARENT_TREE)
        self.ci_run["head_branch"]=m["integration_branch"]
        completion=dict(mission_id=m["mission_id"],repository=m["repository"],
            branch=m["integration_branch"],head_sha=HEAD,original_goal=m["goal"],
            original_criteria=m["criteria"],semantic_certification=False)
        record={**completion,"completion_sha256":digest(completion)}
        observed={**m,"status":"completed","integration":{"head_sha":HEAD,
                  "initial_base_sha":PARENT,"base_tree":PARENT_TREE},"completion":record}
        # Terminal native fixture; not an actual worker/test run.
        with patch("collaboration_dynamic_evidence.project",return_value=descriptor()):
            self.bridge.observe(lambda origin:observed)
        self.assertTrue(self.report_tick())
        self.assertEqual(read_message(self.remote.posts[-1]["body"])["payload"]["evidence"],descriptor())

    def review_root(self,decision=None):
        self.setup_review()
        original=self.b.request
        def request(path,body=None):
            if path==f"/repos/{REPO}/git/commits/{PARENT}":
                return dict(sha=PARENT,tree={"sha":PARENT_TREE},parents=[]),""
            if path==f"/repos/{REPO}/git/trees/{PARENT_TREE}?recursive=1":
                return dict(sha=PARENT_TREE,truncated=False,tree=[]),""
            return original(path,body)
        self.b.request=request
        self.configure_ci(self.b)
        def assess(data):
            self.assertTrue(data["source"]["scope_verified"])
            self.assertTrue(data["source"]["base_verified"])
            self.assertEqual(data["source"]["authorized_root"]["complete_parents"],[PARENT])
            self.assertEqual(data["source"]["selected_ci"]["head_sha"],HEAD)
            self.assertFalse(data["source"]["authorized_root"]["global_merge_history_verified"])
            return dict(evidence_sha256=data["evidence_sha256"],verdict="source_consistent",
                        criteria=[dict(index=0,status="supported_by_source",reason="Boundary condition is present")],
                        summary="Source matches the inspected condition.")
        self.assertTrue(self.review_tick(decision or assess))
        self.assertEqual(self.review_row()[0],"assessed")

    def test_h01_root_base_is_bound_in_actual_native_grant_and_pin(self):
        self.setup_bridge()
        self.accepted()
        self.enable()
        self.step()
        p=self.host._mission_policy(self.gen)
        m=self.host.missions.claim_cognition(p)
        mid=m["mission_id"]
        self.assertTrue(self.host.missions.finish_cognition(mid,p,decision=dict(
            action="propose_task",reason="Implement",task="Implement boundary check in a.py")))
        reserved=self.host.missions.reserve_dispatch(p,AdmissionFacts(True,False,{"status":"idle"}))
        self.assertIsNotNone(reserved)
        d=reserved["dispatch"]
        self.assertTrue(self.host.missions.bind_dispatch(mid,d["branch"],1))
        for ref,sha,tree in ((CHAIN["base"]["ref"],"9"*40,PARENT_TREE),
                            (CHAIN["base"]["ref"],PARENT,"9"*40)):
            self.assertFalse(self.host.missions.pin_initial_base(mid,1,p,base_ref=ref,base_sha=sha,base_tree=tree))
        self.assertTrue(self.host.missions.pin_initial_base(mid,1,p,base_ref=CHAIN["base"]["ref"],
                             base_sha=PARENT,base_tree=PARENT_TREE))
        self.assertEqual(self.latest()["integration"]["initial_base_sha"],PARENT)

    def test_h02_remote_review_ci_ack_and_exact_dependent_grant(self):
        self.completed_root()
        self.review_root()
        self.assertEqual(self.view(self.b)["commitments"][0]["state"],"reported")
        self.assertTrue(self.tick(self.b))
        ack=read_message(self.remote.posts[-1]["body"])
        self.assertEqual(ack["kind"],"acknowledge")
        self.assertEqual(len(self.remote.posts),4)
        predecessor=ack["commitment_id"]
        def next_offer(data):
            return dict(action="offer",number=2,text="Continue with the dependent module",
                offer=dict(performer="silverwolf",mode="development",goal="Use the implemented boundary check",
                           criteria=["Correct integration"],paths=["b.py"],dependencies=[predecessor],
                           deadline=1900,supersedes=None))
        self.assertTrue(self.tick(self.a,next_offer))
        self.assertTrue(self.tick(self.a))
        self.assertTrue(self.tick(self.b,self.accept))
        self.assertTrue(self.tick(self.b))
        other=DynamicNative(self.b)
        self.assertTrue(other.enable(self.m["id"],1,owner=42,generation=self.gen))
        original=self.root
        self.root=original/"second-host"
        self.root.mkdir()
        try:
            host=native.Host(self,other)
        finally:
            self.root=original
        native_tick(host,other,self.gen)
        m=host.missions.latest(host._mission_policy(self.gen))
        self.assertIsNotNone(m)
        self.assertEqual(m["shared_origin"]["base"],dict(ref="refs/heads/"+self.ci_run["head_branch"],sha=HEAD))
        self.assertEqual(m["shared_origin"]["dynamic"]["base_tree"],TREE)
        self.assertEqual(m["shared_origin"]["dynamic"]["dependency"]["ack_event_id"],ack["event_id"])
        self.assertEqual(m["shared_origin"]["paths"],["b.py"])
        self.assertFalse(m["merge_allowed"])
        self.assertTrue(other.live_origins(self.gen,self.owners))
        # Altered local verification proof invalidates the exact origin.
        with closing(self.b.store.connect()) as db,db:
            raw=db.execute("SELECT proof FROM dynamic_chain_acks").fetchone()[0]
            p=decode(raw)
            p["review_sha256"]="0"*64
            from collaboration_protocol import encode
            db.execute("UPDATE dynamic_chain_acks SET proof=?",(encode(p),))
        self.assertFalse(other.live_origins(self.gen,self.owners))
        self.assertEqual(host.missions.latest(host._mission_policy(self.gen))["status"],"invalidated")

    def test_h03_missing_or_failed_ci_cannot_acknowledge(self):
        self.completed_root()
        self.review_root()
        self.job["conclusion"]="failure"
        self.review_tick()
        self.assertEqual(len(self.remote.posts),3)
        self.assertEqual(self.view(self.b)["commitments"][0]["state"],"reported")
        with closing(self.b.store.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM dynamic_chain_acks").fetchone(),(0,))
        self.job["conclusion"]="success"
        self.assertTrue(self.tick(self.b))
        self.assertEqual(read_message(self.remote.posts[-1]["body"])["kind"],"acknowledge")

    def test_h04_ci_identity_checks(self):
        self.configure_ci(self.b)
        def check():
            return ci_observation(self.b,self.m,HEAD,lambda:True)
        self.assertIsNotNone(check())
        for name,bad in (("head_sha","9"*40),("head_repository",{"id":100}),("path",".github/workflows/other.yml"),
                         ("status","in_progress"),("conclusion","failure")):
            old=self.ci_run[name]
            self.ci_run[name]=bad
            self.assertIsNone(check(),name)
            self.ci_run[name]=old
        for name,bad in (("head_sha","9"*40),("name","other"),("run_id",99),("run_attempt",2),("conclusion","skipped")):
            old=self.job[name]
            self.job[name]=bad
            self.assertIsNone(check(),name)
            self.job[name]=old

    def test_h05_chain_policy_and_legacy_dependency_fail_closed(self):
        self.assertTrue(valid_chain(CHAIN))
        with self.assertRaises(ProtocolError):
            objective({**self.m,"paths":["a.py",CHAIN["ci"]["path"]]})
        from collaboration_dynamic_chain import dependency_base
        with closing(self.a.store.connect()) as db:
            self.assertIsNone(dependency_base(db,self.a.neg,
                {"manifest":{k:v for k,v in self.m.items() if k!="chain"}},
                {"offer":{"dependencies":["a"*32]}},{}))
            self.assertIsNone(dependency_base(db,self.a.neg,{"manifest":self.m},
                {"offer":{"dependencies":["a"*32,"b"*32]}},{}))


    def test_sec02f5e2_remote_completion_actual_report_review_and_chain_ack(self):
        from test_collaboration_dynamic_evidence import remote_completed_fixture
        self.setup_bridge()
        self.accepted()
        self.enable()
        self.step()
        m=self.latest()
        observed,cp,desc=remote_completed_fixture(m,m["shared_origin"])
        self.ci_run["head_branch"]=m["integration_branch"]
        # Real projection, native report and peer gate; remote Git and
        # prior terminal mission evidence are controlled fixtures.
        with patch("mission_snapshot.candidate",return_value=cp):
            self.bridge.observe(lambda origin:observed)
        self.assertTrue(self.report_tick())
        report=read_message(self.remote.posts[-1]["body"])
        self.assertEqual(report["kind"],"report")
        self.assertEqual(report["payload"]["evidence"],desc)
        self.assertIsNone(desc["test_observation_sha256"])
        self.review_root()
        self.job["conclusion"]="failure"
        self.review_tick()
        self.assertEqual(self.view(self.b)["commitments"][0]["state"],"reported")
        self.assertEqual(len(self.remote.posts),3)
        self.job["conclusion"]="success"
        self.assertTrue(self.tick(self.b))
        self.assertEqual(read_message(self.remote.posts[-1]["body"])["kind"],"acknowledge")
        self.assertEqual(len(self.remote.posts),4)
        self.assertEqual(self.view(self.b)["commitments"][0]["state"],"acknowledged")
        self.assertFalse(self.view(self.b)["execution_authorized"])

    def test_sec02f5e2_bad_remote_descriptor_is_not_legacy_success_report(self):
        from test_collaboration_dynamic_evidence import remote_completed_fixture
        self.setup_bridge()
        self.accepted()
        self.enable()
        self.step()
        m=self.latest()
        observed,cp,_=remote_completed_fixture(m,m["shared_origin"])
        observed["remote_evidence"]={}
        with patch("mission_snapshot.candidate",return_value=cp):
            self.bridge.observe(lambda origin:observed)
        self.assertTrue(self.report_tick())
        report=read_message(self.remote.posts[-1]["body"])
        self.assertEqual(report["kind"],"report")
        self.assertEqual(report["payload"]["status"],"unknown")
        self.assertNotIn("evidence",report["payload"])

    def test_cr074_old_unknown_review_upgrades_once_without_relaunch(self):
        from collaboration_dynamic_review import root_binding,SourceReview
        self.completed_root()
        def unknown(data):
            self.assertFalse(data["source"]["base_verified"])
            return dict(evidence_sha256=data["evidence_sha256"],verdict="unknown",
                criteria=[dict(index=0,status="unknown",reason="Original base not bound")],
                summary="Legacy evidence insufficient")
        with patch("collaboration_dynamic_review.root_binding",return_value=None):
            self.review_root(unknown)
        old=self.review_row()
        self.assertEqual(decode(old[2])["verdict"],"unknown")
        with closing(self.b.store.connect()) as db:
            used=db.execute("SELECT used FROM dynamic_negotiation WHERE objective_id=?",(self.m["id"],)).fetchone()[0]
            claim=decode(db.execute("SELECT claim FROM dynamic_source_reviews").fetchone()[0])
        prior=decode(old[1])
        self.assertIsNotNone(root_binding(claim,prior["declared_delta"],prior["parents"]))
        self.assertIsNone(root_binding(claim,prior["declared_delta"],["9"*40]))
        bad=deepcopy(claim)
        bad["manifest"]["chain"]["base"]["sha"]="9"*40
        self.assertIsNone(root_binding(bad,prior["declared_delta"],prior["parents"]))
        def updated(data):
            source=data["source"]
            self.assertTrue(source["base_verified"])
            self.assertTrue(source["declared_delta"]["original_base_authority_verified"])
            self.assertEqual(source["selected_ci"]["job_id"],12)
            return dict(evidence_sha256=data["evidence_sha256"],verdict="source_consistent",
                criteria=[dict(index=0,status="supported_by_source",reason="Bound root and inspected source")],
                summary="Scoped result consistent")
        self.assertTrue(self.review_tick(updated,cid="review-v2-cid"))
        with closing(self.b.store.connect()) as db:
            self.assertEqual(db.execute("SELECT state,source,assessment FROM dynamic_source_review_history").fetchone(),old)
            self.assertEqual(db.execute("SELECT used FROM dynamic_negotiation WHERE objective_id=?",(self.m["id"],)).fetchone()[0],used+1)
            self.assertEqual(db.execute("SELECT count(*) FROM dynamic_source_review_history").fetchone(),(1,))
        self.assertEqual(decode(self.review_row()[2])["verdict"],"source_consistent")
        self.assertEqual(len(self.rows()),1)
        self.assertTrue(self.tick(self.b))
        self.assertEqual(read_message(self.remote.posts[-1]["body"])["kind"],"acknowledge")
        self.assertEqual(len(self.remote.posts),4)

    def test_cr074_legacy_failure_is_reassessable_only_on_new_chain_checkpoint(self):
        from collaboration_dynamic_objective import ObjectiveAssessment,checkpoint
        from collaboration_protocol import encode
        self.completed_root()
        # Simulate the old assessment checkpoint contract, using a real
        # claim/debit and terminal failure rather than rewriting its state.
        self.b.objective_assessment=ObjectiveAssessment(self.b)
        verified=self.b.scan(self.control,generation=self.gen,owners=self.owners,permitted=lambda:True)
        def legacy(*args,**kwargs):
            v=checkpoint(*args,**kwargs)
            if v:
                v=dict(v)
                v.pop("assessment_contract_version",None)
                v["facts"]=[f for f in v["facts"] if f["kind"]!="authenticated_history_event"]
            return v
        with patch("collaboration_dynamic_objective.checkpoint",side_effect=legacy):
            q=self.b.objective_assessment.claim(self.gen,self.owners,verified)
            self.assertIsNotNone(q)
            self.b.objective_assessment.fail(q,"format_failed")
            self.assertIsNone(self.b.objective_assessment.claim(self.gen,self.owners,verified))
        v2=self.b.objective_assessment.claim(self.gen,self.owners,verified)
        self.assertIsNotNone(v2)
        self.assertNotEqual(q["checkpoint_sha256"],v2["checkpoint_sha256"])
        self.assertEqual(v2["checkpoint"]["assessment_contract_version"],2)
        history=[f for f in v2["checkpoint"]["facts"] if f["kind"]=="authenticated_history_event"]
        self.assertEqual({f["event_kind"] for f in history},{"offer","accept"})
        offer=next(f for f in history if f["event_kind"]=="offer")
        accept=next(f for f in history if f["event_kind"]=="accept")
        self.assertEqual(accept["previous"],offer["id"].split(":",1)[1])
        self.b.objective_assessment.fail(v2,"format_failed")
        self.assertIsNone(self.b.objective_assessment.claim(self.gen,self.owners,verified))
        with closing(self.b.store.connect()) as db:
            self.assertEqual(db.execute("SELECT state FROM dynamic_objective_assessments ORDER BY rowid").fetchall(),
                             [("format_failed",),("format_failed",)])
