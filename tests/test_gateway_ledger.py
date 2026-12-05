"""Offline SEC-02c durability and adapter integration fixtures."""
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from agent_control import ControlState
from agent_events import EventJournal
from gateway_ledger import GatewayLedger,GatewayRunner
from github_gateway_mutation import Submission
from github_gateway_read import oid
import test_github_gateway_mutation as fixture


class GatewayLedgerTests(TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name)
        self.journal=EventJournal(root/"events.db","bot-5")
        self.control=ControlState(str(root/"control.json"))
        self.f=fixture.MutationTests()
        self.f.setUp()
        self.g=replace(self.f.g,generation=0,max_operations=2)
        self.facts=replace(self.f.facts,generation=0)
        self.ledger=GatewayLedger(self.journal,self.control)
        self.active=True

    def facts_reader(self,db,grant):
        return replace(self.facts,active=self.active)

    def raw(self,id="f"*32,grant=None,**kw):
        g=grant or self.g
        return self.f.f.request(request_id=id,authority_sha256=g.digest(),**kw)

    def reserve(self,raw=None,grant=None):
        return self.ledger.reserve(grant or self.g,raw or self.raw(),facts_reader=self.facts_reader)

    def submission(self,ticket):
        return Submission(ticket.authority_sha256,ticket.request_id,ticket.request_sha256,
            "commit_files","R_fixture","REF_fixture",self.f.f.head,self.f.expected,"1"*64)

    def begin(self,ticket,s=None,raw=None):
        return self.ledger.begin_submission(ticket,self.g,raw or self.raw(),
            s or self.submission(ticket),facts_reader=self.facts_reader)

    def state(self):
        return [r["state"] for r in self.ledger.status(self.g.authority_id)]

    def test_paid_attempt_and_replay_after_restart(self):
        t=self.reserve()
        self.assertIsNotNone(t)
        self.assertIsNone(self.reserve())
        self.assertTrue(self.ledger.finish(t))
        self.ledger=GatewayLedger(self.journal,self.control)
        self.assertIsNone(self.reserve())
        t2=self.reserve(self.raw("1"*32))
        self.assertEqual(t2.ordinal,2)
        self.ledger.finish(t2)
        self.assertIsNone(self.reserve(self.raw("2"*32)))
        self.assertEqual(self.state(),["not_submitted","not_submitted"])

    def test_stop_and_exact_submission_binding(self):
        t=self.reserve()
        self.assertFalse(self.begin(t,replace(self.submission(t),request_sha256="0"*64)))
        self.assertFalse(self.begin(t,raw=self.raw(edits=[dict(path="src/a.py",expected_blob=None,text="other")])))
        self.active=False
        self.assertFalse(self.begin(t))
        self.active=True
        self.control.stop()
        self.assertFalse(self.begin(t))
        self.assertTrue(self.ledger.finish(t))
        self.assertEqual(self.state(),["not_submitted"])

    def test_crash_recovery_blocks_uncertain_branch_even_with_new_grant(self):
        t=self.reserve()
        self.assertTrue(self.begin(t))
        self.assertFalse(self.begin(t))
        self.ledger=GatewayLedger(self.journal,self.control)
        self.assertEqual(self.ledger.recover(),dict(abandoned=0,uncertain=1))
        self.assertEqual(self.state(),["uncertain"])
        self.assertIsNone(self.reserve(self.raw("1"*32)))
        g=replace(self.g,authority_id="2"*32,source_sha256="3"*64)
        self.assertIsNone(self.reserve(self.raw("1"*32,grant=g),g))
        self.assertFalse(self.ledger.finish(t))

    def test_pre_submission_crash_abandons_without_refund(self):
        t=self.reserve()
        self.assertEqual(self.ledger.recover(),dict(abandoned=1,uncertain=0))
        self.assertFalse(self.begin(t))
        self.assertIsNone(self.reserve())
        self.assertEqual(self.reserve(self.raw("1"*32)).ordinal,2)

    def test_changed_authority_or_new_id_same_source_rejected(self):
        t=self.reserve()
        self.ledger.finish(t)
        for g in (replace(self.g,max_operations=3),replace(self.g,authority_id="2"*32)):
            self.assertIsNone(self.reserve(self.raw("1"*32,grant=g),g))

    def test_real_adapter_seam_records_receipt_no_text(self):
        a=self.f.adapter(*self.f.inputs(),self.f.receipt())
        run=GatewayRunner(self.ledger,a,self.facts_reader)
        result=run.run(self.g,self.raw())
        self.assertEqual(result.state,"observed")
        self.assertEqual(self.state(),["observed"])
        self.assertIsNone(run.run(self.g,self.raw()))
        self.assertEqual(len(self.f.opener.calls),4)
        with closing(self.journal._connect()) as db:
            row=db.execute("SELECT submission,result FROM gateway_operations").fetchone()
            self.assertNotIn(b"changed",row[0])
            self.assertNotIn(b"changed",row[1])

    def test_transport_uncertainty_blocks_new_requests(self):
        a=self.f.adapter(*self.f.inputs(),dict(errors=[dict(message="lost result")]))
        run=GatewayRunner(self.ledger,a,self.facts_reader)
        self.assertEqual(run.run(self.g,self.raw()).state,"uncertain")
        self.assertEqual(self.state(),["uncertain"])
        self.assertIsNone(run.run(self.g,self.raw("1"*32)))
        self.assertEqual(len(self.f.opener.calls),4)

    def test_read_budget_and_historical_projection_omit_text(self):
        f=self.f.f
        blob=dict(__typename="Blob",oid=f.sha,byteSize=9,isBinary=False,isTruncated=False,text="print(1)\n")
        a=self.f.adapter(f.scope(),f.obj(f.root_tree),f.obj(f.subtree),f.obj(blob))
        raw=self.raw(operation="read_file")
        v=json.loads(raw)
        del v["edits"]
        v["path"]="src/a.py"
        result=GatewayRunner(self.ledger,a,self.facts_reader).run(self.g,json.dumps(v))
        self.assertEqual(result.files[0].text,"print(1)\n")
        self.assertEqual(self.state(),["observed"])
        record=self.ledger.status(self.g.authority_id)[0]["result"]
        self.assertEqual(record["files"],[dict(path="src/a.py",blob_sha=f.sha)])
        self.assertNotIn("text",record["files"][0])
