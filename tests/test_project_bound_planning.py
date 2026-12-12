"""Scoped production proposal: host identifiers and exact CWA receipts."""
from unittest import TestCase
from copy import deepcopy

from gateway_cwa import GatewayCwaTransport
from gateway_cognition import GatewayCognition
from project_kernel import canonical
from project_planning_recovery import Failure
import test_project_gateway_planning as fixture
from test_gateway_cwa import ProtectedCwaTests


def semantic(path, *, action="add"):
    return dict(op=action,title="Fix allocation",description="Correct boundary behavior",
                criteria=["Preserve API"],priority=70,depends_on=[],gateway_paths=[path])


class HostBoundPlanningTests(TestCase):
    def setUp(self):
        self.s=fixture.ScopedPlanningTests()
        self.addCleanup(self.s.doCleanups)
        self.s.setUp()
        self.f=self.s.f
        self.s.save()
        self.provider=ProtectedCwaTests()
        self.addCleanup(self.provider.doCleanups)
        self.provider.setUp()
        self.provider.journal=self.f.j
        self.provider.transport=GatewayCwaTransport(self.provider.client,self.f.j,self.provider.control)
        gateway=GatewayCognition(self.provider.transport)
        self.f.l.send=lambda prompt,*,purpose,client,**kw:gateway.collaboration(prompt,purpose=purpose,**kw)

    def proposal(self, ops):
        return canonical(dict(schema="project.planning.semantic.v2",reason="Correct defects",ops=ops))

    def turn(self,ops):
        with self.provider.send(self.proposal(ops)):
            return self.f.l.turn_bound(self.s.c,source=self.s.source)

    def status(self):
        return self.f.l.status(self.s.c["id"],owner=10,policy=self.f.p)

    def finish(self,d,cid):
        return self.f.l.finish(self.s.c,self.f.p,decision=d,cid=cid,bound=True)

    def test_host_assigns_keys_and_digests_from_verified_response(self):
        d,cid=self.turn([semantic("a.py"),semantic("src/b.py")])
        self.assertEqual(d["request_sha256"],self.s.c["request_sha256"])
        self.assertEqual(d["source_sha256"],self.s.sha)
        self.assertEqual(len({o["key"] for o in d["ops"]}),2)
        for o in d["ops"]:
            self.assertRegex(o["key"],r"^[a-z][a-z0-9_-]{0,31}$")
        self.assertTrue(self.finish(d,cid))
        self.assertEqual(self.status()["state"],"applied")
        self.assertEqual(len(self.s.view()["tasks"]),2)
        self.assertEqual(self.s.a.tick()["kind"],"mission")
        self.assertEqual(len(self.provider.calls),1)

    def test_other_prompt_receipt_cannot_bind_to_claim(self):
        with self.provider.send(self.proposal([semantic("a.py")])):
            result=self.provider.transport.turn("different prompt",purpose="gateway.project_planning")
        self.f.l.send=lambda *args,**kw:__import__("types").SimpleNamespace(
            text=result.text,conversation=__import__("types").SimpleNamespace(conversation_id=result.conversation_id))
        with self.assertRaises(Failure) as e:
            self.f.l.turn_bound(self.s.c,source=self.s.source)
        self.assertEqual(e.exception.code,"gateway_response_receipt_unverified")
        self.f.l.finish(self.s.c,self.f.p,failure=e.exception,bound=True)
        self.assertEqual(self.s.view()["revision"],0)
        self.assertIsNone(self.s.a.tick())

    def test_model_cannot_inject_key_or_digest(self):
        from project_bound_planning import decision
        for bad in (dict(semantic("a.py"),key="pretend"),
                    dict(semantic("a.py"),source_sha256="0"*64)):
            with self.assertRaisesRegex(ValueError,"task_fields"):
                decision(self.proposal([bad]),self.s.c,self.s.sha)
        self.assertEqual(self.s.view()["revision"],0)

    def test_scope_denial_and_overlap_still_rejected(self):
        from project_bound_planning import decision
        for ops in ([semantic("outside.py")],[semantic("a.py"),semantic("a.py")],
                    [dict(semantic("a.py"),depends_on=["other"])]):
            with self.assertRaises(ValueError):
                decision(self.proposal(ops),self.s.c,self.s.sha)
        self.assertEqual(self.s.view()["revision"],0)

    def test_changed_decision_not_accepted_at_finish(self):
        d,cid=self.turn([semantic("a.py")])
        d["ops"][0]["description"]="Different task"
        self.assertTrue(self.finish(d,cid))
        self.assertEqual(self.status()["state"],"failed")
        self.assertEqual(self.s.view()["revision"],0)
        self.assertIsNone(self.s.a.tick())

    def test_changed_receipt_not_accepted_at_finish(self):
        d,cid=self.turn([semantic("a.py")])
        with self.f.k.transaction(write=True) as db:
            db.execute("UPDATE gateway_cwa_turns SET receipt=x'7b7d'")
        self.assertTrue(self.finish(d,cid))
        self.assertEqual(self.status()["state"],"failed")
        self.assertEqual(self.s.view()["revision"],0)

    def test_revocation_after_response_never_applies(self):
        d,cid=self.turn([semantic("a.py")])
        self.f.a.revoke(self.s.gid,owner=10,policy=self.f.p,message_id=80)
        self.assertFalse(self.finish(d,cid))
        self.assertEqual(self.s.view()["revision"],0)
        self.assertIsNone(self.s.a.tick())

    def test_no_change_is_idle(self):
        d,cid=self.turn([])
        self.assertTrue(self.finish(d,cid))
        self.assertEqual(self.status()["state"],"no_change")
        self.assertIsNone(self.s.a.tick())

    def test_duplicate_send_for_same_exact_claim_denied_before_transport(self):
        d,cid=self.turn([semantic("a.py")])
        with self.assertRaises(Failure) as e:
            self.f.l.turn_bound(self.s.c,source=self.s.source)
        self.assertEqual(e.exception.code,"planning_bound_attempt_exists")
        self.assertEqual(len(self.provider.calls),1)
        self.assertTrue(self.finish(d,cid))

    def test_response_format_recovery_still_uses_new_budgeted_claim(self):
        with self.provider.send(self.proposal([dict(semantic("a.py"),priority="high")])):
            with self.assertRaises(Failure) as e:
                self.f.l.turn_bound(self.s.c,source=self.s.source)
        self.assertEqual((e.exception.stage,e.exception.code),("response","task_priority"))
        self.assertTrue(self.f.l.finish(self.s.c,self.f.p,failure=e.exception,bound=True))
        v=self.f.d.preview(self.s.gid,owner=10,policy=self.f.p)
        self.assertEqual(v["reason"],"planning_failure_recovery")
        r=self.s.a.tick()
        self.assertEqual(r["kind"],"plan")
        c=self.f.l.claim(self.f.p)
        self.assertIsNotNone(c)
        self.assertTrue(self.f.l.record_source(c,self.f.p,self.s.source))
        with self.provider.send(self.proposal([semantic("a.py"),semantic("src/b.py")])):
            d,cid=self.f.l.turn_bound(c,source=self.s.source)
        self.assertTrue(self.f.l.finish(c,self.f.p,decision=d,cid=cid,bound=True))
        self.assertEqual(self.f.l.status(c["id"],owner=10,policy=self.f.p)["state"],"applied")
        self.assertEqual(self.f.a.show(self.s.gid,owner=10,policy=self.f.p)["used"],
                         dict(plan=2,mission=0))
        self.assertEqual(self.s.a.tick()["kind"],"mission")
        self.assertEqual(len(self.provider.calls),2)

    def test_bound_scope_violation_not_recoverable(self):
        with self.provider.send(self.proposal([semantic("outside.py")])):
            with self.assertRaises(Failure) as e:
                self.f.l.turn_bound(self.s.c,source=self.s.source)
        self.assertEqual(e.exception.code,"planning_gateway_task_scope")
        self.assertTrue(self.f.l.finish(self.s.c,self.f.p,failure=e.exception,bound=True))
        self.assertFalse(self.status()["failure"]["recovery_eligible"])
        self.assertIsNone(self.s.a.tick())

    def test_bound_revise_preserves_key_and_cannot_revise_accepted(self):
        from project_bound_planning import decision
        c=deepcopy(self.s.c)
        c["context"]["tasks"]=[dict(key="existing-key",state="open",gateway_paths=["a.py"])]
        d=decision(self.proposal([semantic("a.py",action="revise")]),c,self.s.sha)
        self.assertEqual(d["ops"][0]["key"],"existing-key")
        c["context"]["tasks"][0]["state"]="accepted"
        with self.assertRaisesRegex(ValueError,"planning_gateway_revision_scope"):
            decision(self.proposal([semantic("a.py",action="revise")]),c,self.s.sha)
