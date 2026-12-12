"""Real local admission, failure settlement and bounded planning recovery."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from agent_events import EventJournal
from mission_state import MissionStore
from project_agency import AgencyStore
from project_agency_admission import AgencyAdmission
from project_agency_runtime import ActivityRuntime
from project_kernel import ProjectKernel, canonical
from project_opportunities import OpportunityDiscovery
from project_planning import PlanningLane
from project_planning_recovery import Failure, retry_op
from project_standing_authority import WINDOW_LIMITS
import test_project_gateway_planning as fixture


class RecoveryTests(TestCase):
    def setUp(self):
        self.s=fixture.ScopedPlanningTests()
        self.addCleanup(self.s.doCleanups)
        self.s.setUp()
        self.f=self.s.f
        self.s.save()
        self.base=self.s.c["agency_origin"]["opportunity"]

    def preview(self):
        return self.f.d.preview(self.s.gid,owner=10,policy=self.f.p)

    def used(self):
        return self.f.a.show(self.s.gid,owner=10,policy=self.f.p)["used"]

    def status(self,c=None):
        return self.f.l.status((c or self.s.c)["id"],owner=10,policy=self.f.p)

    def reject(self,*,claim=None,mutate=None,text=None,cid="failed-response"):
        c=claim or self.s.c
        d=dict(request_sha256=c["request_sha256"],source_sha256=self.s.sha,
               reason="Useful work",ops=[fixture.op("first","a.py")])
        if mutate:
            mutate(d)
        else:
            d["ops"][0]["priority"]="high"
        self.f.l.send.return_value=SimpleNamespace(
            text=canonical(d) if text is None else text,
            conversation=SimpleNamespace(conversation_id=cid))
        with self.assertRaises(Failure) as e:
            self.f.l.turn(c,source=self.s.source)
        self.assertTrue(self.f.l.finish(c,self.f.p,failure=e.exception))
        self.assertEqual(self.status(c)["state"],"failed")
        return self.status(c)["failure"]

    def claim_retry(self):
        v=self.preview()
        self.assertEqual(v["reason"],"planning_failure_recovery")
        self.assertEqual(v["candidate"]["opportunity"],retry_op(self.base))
        r=self.s.a.tick()
        self.assertEqual(r["kind"],"plan")
        self.assertEqual(r["opportunity"],retry_op(self.base))
        c=self.f.l.claim(self.f.p)
        self.assertIsNotNone(c)
        self.assertEqual(c["context"],self.s.c["context"])
        self.assertNotEqual(c["request_sha256"],self.s.c["request_sha256"])
        self.assertTrue(self.f.l.record_source(c,self.f.p,self.s.source))
        return c

    def success(self,c,ops=None,cid="recovery-response"):
        self.f.l.send.return_value=SimpleNamespace(text=canonical(dict(
            request_sha256=c["request_sha256"],source_sha256=self.s.sha,
            reason="Reconsidered",ops=[fixture.op("first","a.py")] if ops is None else ops)),
            conversation=SimpleNamespace(conversation_id=cid))
        d,identity=self.f.l.turn(c,source=self.s.source)
        self.assertIn("Previous response",self.f.l.send.call_args.args[0])
        self.assertIn("task_priority",self.f.l.send.call_args.args[0])
        self.assertTrue(self.f.l.finish(c,self.f.p,decision=d,cid=identity))

    def test_rejected_response_new_debit_then_mission(self):
        diagnostic=self.reject()
        self.assertEqual(diagnostic,dict(stage="response",code="task_priority",recovery_eligible=True))
        self.assertEqual(self.s.view()["revision"],0)
        self.assertEqual(self.used(),dict(plan=1,mission=0))
        c=self.claim_retry()
        self.assertIsNone(self.s.a.tick())
        self.success(c)
        self.assertEqual(self.status(c)["state"],"applied")
        self.assertEqual(self.used(),dict(plan=2,mission=0))
        self.assertEqual(self.s.a.tick()["kind"],"mission")
        self.assertEqual(self.used(),dict(plan=2,mission=1))

    def test_second_invalid_response_stops_without_third_debit(self):
        self.reject()
        c=self.claim_retry()
        self.assertFalse(self.reject(claim=c,cid="another-response")["recovery_eligible"])
        self.assertEqual(self.preview()["reason"],"continuous_plan_not_admitted")
        self.assertIsNone(self.s.a.tick())
        self.assertEqual(self.used(),dict(plan=2,mission=0))

    def test_recovery_no_change_is_idle(self):
        self.reject()
        c=self.claim_retry()
        self.success(c,ops=[])
        self.assertEqual(self.status(c)["state"],"no_change")
        self.assertEqual(self.preview()["reason"],"no_ready_tasks")
        self.assertIsNone(self.s.a.tick())

    def test_source_or_request_mismatch_denied_even_if_bad_priority(self):
        self.assertFalse(self.reject(mutate=lambda d:d.update(source_sha256="0"*64))["recovery_eligible"])
        self.assertEqual(self.status()["failure"]["code"],"planning_source_digest")
        self.assertIsNone(self.s.a.tick())

    def test_outside_scope_never_recovers(self):
        diagnostic=self.reject(mutate=lambda d:d["ops"][0].update(gateway_paths=["outside.py"]))
        self.assertEqual(diagnostic["code"],"planning_gateway_task_scope")
        self.assertFalse(diagnostic["recovery_eligible"])
        self.assertIsNone(self.s.a.tick())

    def test_unknown_transport_never_recovers_or_leaks(self):
        self.f.l.send.side_effect=ValueError("private-token https://secret.invalid")
        with self.assertRaises(Failure) as e:
            self.f.l.turn(self.s.c,source=self.s.source)
        self.assertTrue(self.f.l.finish(self.s.c,self.f.p,failure=e.exception))
        self.assertEqual(self.status()["failure"],dict(stage="transport",
            code="transport_or_receipt_unverified",recovery_eligible=False))
        self.assertNotIn("private-token",str(self.status()))
        self.assertIsNone(self.s.a.tick())

    def test_duplicate_response_identity_cannot_recover(self):
        diagnostic=self.reject(cid="main")
        self.assertFalse(diagnostic["recovery_eligible"])
        self.assertIsNone(self.s.a.tick())

    def test_revoke_after_failure_and_changed_route(self):
        self.reject()
        self.assertIsNone(self.s.a.tick(replace(self.f.p,agency_gateway_projects=frozenset())))
        self.f.a.revoke(self.s.gid,owner=10,policy=self.f.p,message_id=50)
        self.assertIsNone(self.s.a.tick())
        new=self.f.a.start_standing(self.s.oid,self.s.a.sha,owner=10,policy=self.f.p,
                                    message_id=51,planning=True)
        self.assertIsNone(self.f.d.preview(new,owner=10,policy=self.f.p)["candidate"])

    def test_revoke_after_new_admission_before_claim(self):
        self.reject()
        r=self.s.a.tick()
        self.f.a.revoke(self.s.gid,owner=10,policy=self.f.p,message_id=50)
        self.assertIsNone(self.f.l.claim(self.f.p))
        self.assertEqual(self.f.l.status(r["operation_id"],owner=10,policy=self.f.p)["state"],"stale")
        self.assertEqual(self.used(),dict(plan=2,mission=0))

    def test_tampered_source_or_binding_fail_closed(self):
        self.reject()
        with self.f.k.transaction(write=True) as db:
            db.execute("UPDATE project_planning_sources SET body='{}' WHERE request_id=?",
                       (self.s.c["id"],))
        self.assertIsNone(self.s.a.tick())
        self.assertEqual(self.used(),dict(plan=1,mission=0))

    def test_owner_change_offers_new_signal_not_recovery(self):
        self.reject()
        self.f.n.remember(self.f.pid,dict(base_revision=0,kind="decision",
             title="New constraint",body="New direction"),owner=10,policy=self.f.p,message_id=50)
        v=self.preview()
        self.assertEqual(v["reason"],"new_planning_signal")
        self.assertNotEqual(v["candidate"]["opportunity"],retry_op(self.base))

    def test_profile_budget_blocks_recovery_until_window_opens(self):
        self.reject()
        other=self.f.k.objective(self.f.pid,"Other",["Pass"],owner=10,policy=self.f.p,message_id=50)
        gid=self.f.a.start_standing(other,self.s.a.sha,owner=10,policy=self.f.p,
                                    message_id=51,planning=True)
        with self.f.k.transaction(write=True) as db:
            for i in range(WINDOW_LIMITS["plan"]-1):
                self.assertIsNotNone(self.f.a.reserve(db,gid,"plan",f"{i+100:064x}",self.f.p))
        self.f.a.revoke(gid,owner=10,policy=self.f.p,message_id=52)
        self.assertEqual(self.preview()["reason"],"planning_recovery_capacity_unavailable")
        self.assertIsNone(self.s.a.tick())
        self.f.now+=3601
        self.assertEqual(self.preview()["reason"],"planning_failure_recovery")

    def test_restart_after_failed_response_and_interrupted_retry(self):
        self.reject()
        j=EventJournal(self.f.j.path,"bot-5")
        k=ProjectKernel(j,clock=lambda:self.f.now)
        a=AgencyStore(k)
        m=MissionStore(j,clock=lambda:self.f.now)
        lane=PlanningLane(self.f.g,self.f.i,Mock(),Mock(),self.f.l.registry)
        d=OpportunityDiscovery(a,lane)
        r=ActivityRuntime(d,AgencyAdmission(d,m))
        self.assertEqual(r.tick(self.f.p,plan_idle=True,mission_idle=True)["opportunity"],retry_op(self.base))
        c=lane.claim(self.f.p)
        self.assertIsNotNone(c)
        lane.recover()
        self.assertEqual(lane.status(c["id"],owner=10,policy=self.f.p)["state"],"interrupted")
        self.assertIsNone(r.tick(self.f.p,plan_idle=True,mission_idle=True))

    def test_historical_failure_without_diagnostic_stays_stopped(self):
        self.f.l.finish(self.s.c,self.f.p)
        with self.f.k.transaction(write=True) as db:
            db.execute("DELETE FROM project_planning_failures WHERE request_id=?",(self.s.c["id"],))
        self.assertIsNone(self.status()["failure"])
        self.assertIsNone(self.s.a.tick())

    def test_successful_recovery_preserves_adaptive_continuation(self):
        from test_project_adaptive_planning import AdaptiveTests
        import test_mission_remote_lifecycle as lifecycle
        self.reject()
        c=self.claim_retry()
        self.success(c,ops=[fixture.op("first","a.py"),fixture.op("second","src/b.py")])
        # Reuse the actual Host completion lifecycle, not an injected accepted row.
        a=AdaptiveTests()
        self.addCleanup(a.doCleanups)
        a.s=self.s
        a.a=self.s.a
        self.f.oid=self.s.oid
        self.f.gid=self.s.gid
        a.work_id=42
        lifecycle.RemoteLifecycleTests.setUp(a)
        a.complete()
        self.assertEqual(self.preview()["reason"],"ready_task_continuation")
        self.assertEqual(self.preview()["candidate"]["task_key"],"second")
        a.work_id=43
        lifecycle.RemoteLifecycleTests.setUp(a)
        a.complete()
        self.assertEqual(a.finish_replan(),"no_change")
        self.assertEqual(self.preview()["reason"],"no_ready_tasks")
        self.assertEqual(self.used(),dict(plan=3,mission=2))

    def test_historical_diagnosis_reads_unique_verified_gateway_receipt_only(self):
        from gateway_cwa import GatewayCwaTransport
        from gateway_cognition import GatewayCognition
        from test_gateway_cwa import ProtectedCwaTests
        from tools.factory10_planning_diagnose import diagnose
        provider=ProtectedCwaTests()
        self.addCleanup(provider.doCleanups)
        provider.setUp()
        provider.journal=self.f.j
        provider.transport=GatewayCwaTransport(provider.client,provider.journal,provider.control)
        gateway=GatewayCognition(provider.transport)
        self.f.l.send=lambda prompt,*,purpose,client,**kw:gateway.collaboration(prompt,purpose=purpose,**kw)
        c=self.s.c
        d=self.s.decision([fixture.op("first","a.py")])
        d["ops"][0]["priority"]="high"
        with provider.send(canonical(d)):
            with self.assertRaises(Failure) as e:
                self.f.l.turn(c,source=self.s.source)
        self.assertTrue(self.f.l.finish(c,self.f.p,failure=e.exception))
        with self.f.k.transaction(write=True) as db:
            # Simulate the prior version which did not record diagnostics.
            db.execute("DELETE FROM project_planning_failures WHERE request_id=?",(c["id"],))
        with self.f.k.transaction() as db:
            before=db.total_changes
            self.assertEqual(diagnose(db,c["id"]),"task_priority")
            self.assertEqual(db.total_changes,before)
        self.assertEqual(len(provider.calls),1)
        self.assertIsNone(self.s.a.tick())

    def test_actual_json_syntax_has_only_one_recovery_candidate(self):
        diagnostic=self.reject(text='{"reason":}')
        self.assertEqual(diagnostic,dict(stage="response",code="response_json_syntax",
                                         recovery_eligible=True))
        c=self.claim_retry()
        self.assertFalse(self.reject(claim=c,text='{"reason":}',cid="second-invalid-json")["recovery_eligible"])
        self.assertIsNone(self.s.a.tick())
