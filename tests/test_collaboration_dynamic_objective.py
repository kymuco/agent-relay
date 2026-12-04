"""Objective assessment: actual local ledgers and controlled external observations."""
from contextlib import closing
import json
from types import SimpleNamespace
import unittest

from collaboration_dynamic_objective import ObjectiveAssessment,parse
from collaboration_protocol import manifest_digest,ProtocolError,decode
import test_collaboration_dynamic_reporting as fixture


class ObjectiveTests(unittest.TestCase):
    setUp=fixture.ReportingTests.setUp
    node=fixture.ReportingTests.node
    tick=fixture.ReportingTests.tick
    accept=fixture.ReportingTests.accept
    view=fixture.ReportingTests.view
    setup_bridge=fixture.ReportingTests.setup_bridge
    offer_dev=fixture.ReportingTests.offer_dev
    accepted=fixture.ReportingTests.accepted
    enable=fixture.ReportingTests.enable
    step=fixture.ReportingTests.step
    latest=fixture.ReportingTests.latest
    rows=fixture.ReportingTests.rows
    start_native=fixture.ReportingTests.start_native
    expire=fixture.ReportingTests.expire
    report_tick=fixture.ReportingTests.report_tick
    observed_completion=fixture.ReportingTests.observed_completion

    def enable_assessment(self,n):
        n.objective_assessment=ObjectiveAssessment(n)
        n.neg.objective_assessment_enabled=True

    def report(self):
        self.expire()
        self.assertTrue(self.report_tick())
        self.enable_assessment(self.b)

    def evaluate(self,data,recommendation="continue"):
        v=data["checkpoint"]
        self.assertEqual(v["manifest"]["goal"],self.m["goal"])
        self.assertEqual(v["manifest"]["criteria"],self.m["criteria"])
        self.assertFalse(v["integrated_result_verified"])
        self.assertFalse(v["objective_completed"])
        self.assertEqual(v["reported_heads"],[])
        return dict(checkpoint_sha256=data["checkpoint_sha256"],
                    criteria=[dict(index=0,status="unknown",reason="No completed result",
                                   references=[])],recommendation=recommendation,
                    summary="The goal is not established.")

    def assess_tick(self,decision=None,hook=None):
        self.now+=31
        def send(prompt,**kw):
            self.calls.append(prompt)
            self.assertEqual(kw["purpose"],"collaboration.dynamic_objective_assessment")
            data=json.loads(prompt.split("Data JSON:\n",1)[1])
            if hook:
                hook()
            return SimpleNamespace(text=json.dumps(decision(data) if decision else self.evaluate(data)),
                conversation=SimpleNamespace(conversation_id="objective-"+str(len(self.calls))))
        return self.b.tick(self.control,object(),send,generation=self.gen,owners=self.owners,
                           permitted=lambda:self.control.permits(self.gen))

    def records(self):
        with closing(self.b.store.connect()) as db:
            return db.execute("SELECT id,state,assessment FROM dynamic_objective_assessments ORDER BY rowid").fetchall()

    def used(self):
        with closing(self.b.store.connect()) as db:
            return db.execute("SELECT used FROM dynamic_negotiation").fetchone()[0]

    def test_o01_original_criteria_and_one_followup_no_effect(self):
        self.report()
        used=self.used()
        self.assertTrue(self.assess_tick())
        aid,state,raw=self.records()[0]
        self.assertEqual(state,"assessed")
        self.assertEqual(decode(raw)["recommendation"],"continue")
        self.assertEqual(self.used(),used+1)
        self.assertEqual(len(self.remote.posts),3)
        def follow(data):
            self.assertEqual(data["objective_assessment"]["id"],aid)
            return {"action":"wait"}
        self.assertTrue(self.tick(self.b,follow))
        with closing(self.b.store.connect()) as db:
            self.assertEqual(db.execute("SELECT state FROM dynamic_turns WHERE trigger=?",("objective:"+aid,)).fetchone(),("waiting",))
        self.tick(self.b,{"action":"wait"})
        self.assertEqual(len(self.records()),1)
        self.assertEqual(len(self.remote.posts),3)
        self.assertFalse(self.view(self.b)["objective_completed"])
        self.assertIn("Objective assessment assessed · continue",self.b.status(42,self.gen))

    def test_o02_open_commitment_is_not_quiescent(self):
        self.setup_bridge()
        self.accepted()
        self.enable_assessment(self.a)
        verified=self.a.scan(self.control,generation=self.gen,owners=self.owners,
                             permitted=lambda:True)
        self.assertIsNone(self.a.objective_assessment.claim(self.gen,self.owners,verified))

    def test_o03_restart_does_not_replay_assessment(self):
        self.report()
        verified=self.b.scan(self.control,generation=self.gen,owners=self.owners,
                             permitted=lambda:True)
        self.assertIsNotNone(self.b.objective_assessment.claim(self.gen,self.owners,verified))
        used=self.used()
        self.b=self.node("silverwolf")
        self.enable_assessment(self.b)
        self.assertEqual(self.records()[0][1],"interrupted")
        self.assertIsNone(self.b.objective_assessment.claim(self.gen,self.owners,verified))
        self.assertEqual(self.used(),used)

    def test_o04_stop_during_assessment_discards(self):
        self.report()
        self.assertTrue(self.assess_tick(hook=self.control.stop))
        self.assertEqual(self.records()[0][1:],("discarded",None))
        self.assertEqual(len(self.remote.posts),3)

    def test_o05_incomplete_route_blocks_assessment(self):
        self.report()
        self.remote.incomplete=True
        self.assertFalse(self.assess_tick())
        self.assertEqual(self.records(),[])

    def test_o06_stop_candidate_without_evidence_is_rejected(self):
        self.report()
        def invalid(data):
            d=self.evaluate(data,"stop_candidate")
            return d
        self.assertTrue(self.assess_tick(invalid))
        self.assertEqual(self.records()[0][1],"format_failed")
        self.assertFalse(self.view(self.b)["objective_completed"])

    def test_o09_result_followup_is_bound_to_current_project_context(self):
        self.report()
        self.assertTrue(self.assess_tick())
        aid=self.records()[0][0]
        activity=dict(state="current",direction="Improve verified stability",
            criteria=["Evidence supports outcome"],deadline=self.m["deadline"],
            remaining_admissions=1,direction_sha256="a"*64,
            dynamic_sha256=manifest_digest(self.m),execution_authorized=False)
        self.b.neg.project_activity_reader=lambda scope,generation:dict(activity)
        def next_offer(data):
            self.assertEqual(data["objective_assessment"]["id"],aid)
            self.assertEqual(data["project_activity"],activity)
            return dict(action="offer",number=2,text="Investigate the incomplete result.",
                offer=dict(performer="ragna",mode="analysis",goal="Identify the remaining limitation",
                    criteria=["Report limitations"],paths=[],dependencies=[],
                    deadline=self.m["deadline"],supersedes=None))
        self.assertTrue(self.tick(self.b,next_offer))
        with closing(self.b.store.connect()) as db:
            self.assertEqual(db.execute("SELECT state FROM dynamic_turns WHERE trigger=?",
                ("objective:"+aid,)).fetchone(),("queued",))
        activity["state"]="blocked"
        self.assertIsNone(self.b.neg.reserve(self.gen,self.owners,verified={(99,2)}))
        self.assertEqual(len(self.remote.posts),3)
        with closing(self.b.store.connect()) as db:
            self.assertEqual(db.execute("""SELECT o.state FROM dynamic_outbox o
                JOIN dynamic_turns t ON t.id=o.turn_id
                WHERE t.objective_id=? AND t.trigger=?""",
                (self.m["id"],"objective:"+aid)).fetchall(),[("discarded",)])
            self.assertEqual(db.execute("SELECT count(*) FROM dynamic_outbox WHERE state='sent'").fetchone(),(1,))

    def test_o10_expired_unresolved_is_assessable_without_completion(self):
        self.setup_bridge()
        self.accepted()
        # The peer must have observed the acceptance while it was live.
        self.assertTrue(self.tick(self.b,{"action":"wait"}))
        self.enable_assessment(self.b)
        self.now=1900
        def assess(data):
            v=data["checkpoint"]
            fact=next(f for f in v["facts"] if f["kind"]=="local_deadline_observation")
            self.assertEqual(fact["state"],"accepted")
            self.assertFalse(fact["release_observed"])
            self.assertFalse(fact["execution_authorized"])
            return self.evaluate(data,"stop_unresolved")
        self.assertTrue(self.assess_tick(assess))
        self.assertEqual(decode(self.records()[0][2])["recommendation"],"stop_unresolved")
        self.assertFalse(self.view(self.b)["objective_completed"])
        self.assertEqual(self.view(self.b)["commitments"][0]["state"],"accepted")
        self.assertEqual(len(self.remote.posts),2)
        self.assertFalse(self.assess_tick())



class AssessmentContractTests(unittest.TestCase):
    def test_o07_peer_claim_cannot_support_positive_criterion(self):
        v=dict(manifest={"criteria":["Correctness"]},reported_heads=["a"*40],
               facts=[dict(id="r",kind="attributed_report",report={"status":"completed"})])
        d=dict(checkpoint_sha256=manifest_digest(v),criteria=[dict(index=0,status="supported",
               reason="Peer said so",references=["r"])],recommendation="stop_candidate",summary="Done")
        with self.assertRaisesRegex(ProtocolError,"objective_claim_only"):
            parse(json.dumps(d),v)
        d["criteria"][0]["references"]=["invented"]
        with self.assertRaises(ProtocolError):
            parse(json.dumps(d),v)

    def test_o08_single_candidate_advisory_and_multi_head_denial(self):
        v=dict(manifest={"criteria":["Correctness"]},reported_heads=["a"*40],
               facts=[dict(id="n",kind="local_native_observation",report_matches=True)])
        d=dict(checkpoint_sha256=manifest_digest(v),criteria=[dict(index=0,status="supported",
               reason="Local native observation",references=["n"])],recommendation="stop_candidate",summary="Candidate only")
        self.assertEqual(parse(json.dumps(d),v),d)
        v["reported_heads"].append("b"*40)
        d["checkpoint_sha256"]=manifest_digest(v)
        with self.assertRaisesRegex(ProtocolError,"objective_stop_unsupported"):
            parse(json.dumps(d),v)


    def test_o11_expiry_cannot_be_stop_candidate_even_with_positive_result(self):
        v=dict(manifest={"criteria":["Correctness"]},reported_heads=["a"*40],
               facts=[dict(id="n",kind="local_native_observation",report_matches=True),
                      dict(id="x",kind="local_deadline_observation")])
        d=dict(checkpoint_sha256=manifest_digest(v),criteria=[dict(index=0,status="supported",
               reason="Local result",references=["n"])],recommendation="stop_candidate",summary="Candidate")
        with self.assertRaisesRegex(ProtocolError,"objective_stop_unsupported"):
            parse(json.dumps(d),v)
