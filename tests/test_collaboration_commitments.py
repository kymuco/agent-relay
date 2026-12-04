"""Contract tests: two independent replicas, no transport or worker effects."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from collaboration_commitments import CommitmentLedger,SCHEMA,event
from collaboration_protocol import new_id,ProtocolError


class DynamicCommitmentTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.now=1000
        self.accounts={"ragna":1,"wolfie":2,"yuki":3}
        self.m=dict(schema=SCHEMA,id=new_id(),repository="example/repo",repository_id=99,
            participants=sorted(self.accounts),goal="Investigate and improve stability",
            criteria=["Evidence supports outcome"],paths=["a.py","b.py"],created_at=1000,
            deadline=2000,max_commitments=8,max_events=40)
        self.a=self.node("ragna")
        self.b=self.node("wolfie")
        for node in (self.a,self.b):
            node.register(self.m,owner=42,generation=0,deadline=2000)

    def node(self,actor):
        return CommitmentLedger(self.root/(actor+".db"),actor,self.accounts,clock=lambda:self.now)

    def apply(self,e,node=None,**kw):
        args=dict(author_id=self.accounts[e["actor"]],repository="example/repo",
                  repository_id=99,generation=0,owners={42})
        args.update(kw)
        return (node or self.a).apply(e,**args)

    def both(self,e):
        self.assertTrue(self.apply(e,self.a))
        self.assertTrue(self.apply(e,self.b))

    def offer(self,actor="ragna",performer="wolfie",mode="analysis",paths=None,deps=None,supersedes=None):
        return event(self.m,new_id(),actor,"offer",payload=dict(performer=performer,mode=mode,
            goal="Analyze the evidence",criteria=["Report limitations"],paths=paths or [],
            dependencies=deps or [],deadline=1900,supersedes=supersedes))

    def next(self,previous,actor,kind,payload=None):
        return event(self.m,previous["commitment_id"],actor,kind,
                     previous=previous["event_id"],payload=payload)

    def view(self,node=None):
        return (node or self.a).view(self.m["id"],owner=42,generation=0)

    def item(self,e):
        return next(x for x in self.view()["commitments"] if x["id"]==e["commitment_id"])

    def complete_claim(self,offer,performer,proposer,head=None):
        a=self.next(offer,performer,"accept")
        self.both(a)
        report=self.next(a,performer,"report",dict(status="completed",summary="Fixture observation",
                         head_sha=head,evidence_sha256="a"*64))
        self.both(report)
        ack=self.next(report,proposer,"acknowledge",dict(reason="Received the report"))
        self.both(ack)
        return ack

    def test_c01_dynamic_roles_multiple_obligations_and_dependency(self):
        first=self.offer()
        self.both(first)
        second=self.offer("wolfie","ragna","development",["a.py"],[first["commitment_id"]])
        self.both(second)
        third=self.offer("ragna","ragna","review")
        self.both(third)
        accept=self.next(second,"ragna","accept")
        self.both(accept)
        self.assertFalse(self.item(second)["candidate_ready"])
        self.assertEqual(self.item(second)["dependency_wait"],[first["commitment_id"]])
        report=self.next(accept,"ragna","report",dict(status="completed",summary="Fixture",
                         head_sha="b"*40,evidence_sha256="a"*64))
        with self.assertRaisesRegex(ProtocolError,"dynamic_dependency_not_acknowledged"):
            self.apply(report)
        self.complete_claim(first,"wolfie","ragna")
        self.assertTrue(self.item(second)["candidate_ready"])
        self.both(report)
        self.assertEqual(self.view(),self.view(self.b))
        self.assertFalse(self.view()["objective_completed"])
        self.assertFalse(self.item(second)["execution_authorized"])

    def test_c02_decline_counter_and_immutable_supersession(self):
        old=self.offer()
        self.both(old)
        self.both(self.next(old,"wolfie","decline",dict(reason="Prefer a review")))
        replacement=self.offer("wolfie","ragna","review",supersedes=old["commitment_id"])
        self.both(replacement)
        self.assertEqual(self.item(old)["state"],"declined")
        self.assertEqual(self.item(replacement)["offer"]["supersedes"],old["commitment_id"])
        with self.assertRaisesRegex(ProtocolError,"dynamic_supersession"):
            self.apply(self.offer("wolfie","ragna","review",supersedes=old["commitment_id"]))
        with self.assertRaisesRegex(ProtocolError,"dynamic_commitment_exists"):
            self.apply(event(self.m,old["commitment_id"],"ragna","offer",payload=old["payload"]))

    def test_c03_authenticated_route_and_causal_identity(self):
        e=self.offer()
        for kw in (dict(author_id=2),dict(repository="other/repo"),dict(repository_id=100),dict(owners={9})):
            with self.subTest(kw=kw),self.assertRaises(ProtocolError):
                self.apply(e,**kw)
        self.both(e)
        with self.assertRaisesRegex(ProtocolError,"dynamic_transition_denied"):
            self.apply(self.next(e,"ragna","accept"))
        a=self.next(e,"wolfie","accept")
        self.both(a)
        with self.assertRaisesRegex(ProtocolError,"dynamic_causal_mismatch"):
            self.apply(self.next(e,"wolfie","decline",dict(reason="stale")))
        altered=deepcopy(e)
        altered["payload"]["goal"]="Different"
        with self.assertRaisesRegex(ProtocolError,"dynamic_event_conflict"):
            self.apply(altered)
        self.assertFalse(self.apply(e))

    def test_c04_missing_dependency_retry_and_cycle_prevention(self):
        e=self.offer()
        f=self.offer(deps=[e["commitment_id"]])
        with self.assertRaisesRegex(ProtocolError,"dynamic_dependency_unknown"):
            self.apply(f)
        self.both(e)
        self.both(f)
        bad=deepcopy(e)
        bad["payload"]["dependencies"]=[f["commitment_id"]]
        with self.assertRaises(ProtocolError):
            self.apply(bad)
        self.assertEqual(len(self.view()["commitments"]),2)

    def test_c05_release_handshake_and_conflicting_paths(self):
        a=self.offer(mode="development",paths=["a.py"])
        b=self.offer("wolfie","ragna","development",["a.py"])
        self.both(a)
        self.both(b)
        aa=self.next(a,"wolfie","accept")
        bb=self.next(b,"ragna","accept")
        self.both(aa)
        self.both(bb)
        self.assertFalse(self.item(a)["candidate_ready"])
        self.assertEqual(self.item(b)["path_conflicts"],[a["commitment_id"]])
        r=self.next(aa,"wolfie","release_request",dict(reason="Cannot proceed"))
        self.both(r)
        self.assertFalse(self.item(b)["candidate_ready"])
        self.both(self.next(r,"ragna","release_ack"))
        self.assertTrue(self.item(b)["candidate_ready"])

    def test_c06_restart_expiry_close_and_budget(self):
        e=self.offer()
        self.both(e)
        self.a=self.node("ragna")
        self.assertFalse(self.apply(e))
        self.assertFalse(self.a.register(self.m,owner=42,generation=0,deadline=2000))
        self.assertIsNone(self.a.view(self.m["id"],owner=99,generation=0))
        self.assertFalse(self.a.close(self.m["id"],99))
        self.assertTrue(self.a.close(self.m["id"],42))
        with self.assertRaisesRegex(ProtocolError,"dynamic_grant_not_live"):
            self.apply(self.next(e,"wolfie","accept"))
        self.now=2000
        with self.assertRaisesRegex(ProtocolError,"dynamic_grant_not_live"):
            self.apply(self.next(e,"wolfie","accept"),self.b)
        self.assertFalse(self.view()["authority_live"])

    def test_c07_noncompletion_and_scope(self):
        with self.assertRaisesRegex(ProtocolError,"dynamic_paths"):
            self.offer(mode="development",paths=["outside.py"])
        e=self.offer()
        self.both(e)
        a=self.next(e,"wolfie","accept")
        self.both(a)
        report=self.next(a,"wolfie","report",dict(status="unknown",summary="Missing evidence",
                         head_sha=None,evidence_sha256=None))
        self.both(report)
        with self.assertRaisesRegex(ProtocolError,"dynamic_result_not_completed"):
            self.apply(self.next(report,"ragna","acknowledge",dict(reason="No")))
        self.assertEqual(self.item(e)["state"],"reported")
        self.assertFalse(self.view()["objective_completed"])

    def test_c08_parent_budget_cannot_reset(self):
        for _ in range(self.m["max_commitments"]):
            self.both(self.offer())
        with self.assertRaisesRegex(ProtocolError,"dynamic_commitment_budget"):
            self.apply(self.offer())
        self.a=self.node("ragna")
        self.assertFalse(self.a.register(self.m,owner=42,generation=0,deadline=2000))
        self.assertEqual(self.view()["budget"]["commitments_used"],8)
        changed=deepcopy(self.m)
        changed["max_commitments"]=16
        with self.assertRaisesRegex(ProtocolError,"dynamic_grant_conflict"):
            self.a.register(changed,owner=42,generation=0,deadline=2000)

    def test_c09_event_quota_generation_and_exact_result_identity(self):
        m={**self.m,"id":new_id(),"max_commitments":1,"max_events":3}
        self.m=m
        for node in (self.a,self.b):
            node.register(m,owner=42,generation=0,deadline=2000)
        e=self.offer(mode="development",paths=["a.py"])
        self.both(e)
        a=self.next(e,"wolfie","accept")
        with self.assertRaisesRegex(ProtocolError,"dynamic_grant_not_live"):
            self.apply(a,generation=1)
        self.both(a)
        missing=self.next(a,"wolfie","report",dict(status="completed",summary="No source identity",
                           head_sha=None,evidence_sha256="a"*64))
        with self.assertRaisesRegex(ProtocolError,"dynamic_result_identity"):
            self.apply(missing)
        r=self.next(a,"wolfie","report",dict(status="completed",summary="Fixture",
                     head_sha="b"*40,evidence_sha256="a"*64))
        self.both(r)
        with self.assertRaisesRegex(ProtocolError,"dynamic_event_budget"):
            self.apply(self.next(r,"ragna","acknowledge",dict(reason="Received")))
        self.assertFalse(self.apply(r))
        self.assertEqual(self.view()["budget"]["events_used"],3)
        self.assertEqual(self.item(e)["state"],"reported")


    def test_c10_expired_obligation_requires_bilateral_cleanup(self):
        a=self.offer(mode="development",paths=["a.py"])
        self.both(a)
        aa=self.next(a,"wolfie","accept")
        self.both(aa)
        b=self.offer("wolfie","ragna","development",["a.py"])
        b=event(self.m,b["commitment_id"],b["actor"],"offer",payload={**b["payload"],"deadline":1990})
        self.both(b)
        self.both(self.next(b,"ragna","accept"))
        self.now=1900
        self.assertTrue(self.item(a)["expired_unresolved"])
        self.assertEqual(self.item(a)["state"],"accepted")
        self.assertFalse(self.item(b)["candidate_ready"])
        self.assertEqual(self.item(b)["path_conflicts"],[a["commitment_id"]])
        with self.assertRaisesRegex(ProtocolError,"dynamic_task_deadline"):
            self.apply(self.next(aa,"wolfie","report",dict(status="completed",summary="Late",
                head_sha="a"*40,evidence_sha256="b"*64)))
        with self.assertRaisesRegex(ProtocolError,"dynamic_transition_denied"):
            self.apply(self.next(aa,"ragna","release_request",dict(reason="Peer unavailable")))
        r=self.next(aa,"wolfie","release_request",dict(reason="Deadline elapsed"))
        self.both(r)
        self.assertFalse(self.item(b)["candidate_ready"])
        self.both(self.next(r,"ragna","release_ack"))
        self.assertEqual(self.item(a)["state"],"released")
        self.assertFalse(self.item(a)["expired_unresolved"])
        self.assertTrue(self.item(b)["candidate_ready"])
        self.assertEqual(self.view(),self.view(self.b))
        self.assertFalse(self.view()["objective_completed"])

    def test_c11_expired_offer_decline_only_and_parent_deadline(self):
        e=self.offer()
        self.both(e)
        self.now=1900
        with self.assertRaisesRegex(ProtocolError,"dynamic_task_deadline"):
            self.apply(self.next(e,"wolfie","accept"))
        self.both(self.next(e,"wolfie","decline",dict(reason="Expired")))
        self.assertEqual(self.item(e)["state"],"declined")
        self.now=1899
        f=self.offer()
        self.both(f)
        self.now=2000
        with self.assertRaisesRegex(ProtocolError,"dynamic_grant_not_live"):
            self.apply(self.next(f,"wolfie","decline",dict(reason="Expired")))
