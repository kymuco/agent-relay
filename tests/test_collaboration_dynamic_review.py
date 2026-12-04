"""Independent review through actual adapter, controlled source and model I/O."""
from contextlib import closing
import base64
import hashlib
import json
from types import SimpleNamespace
import unittest

from collaboration_dynamic_review import SourceReview,parse_assessment
from collaboration_protocol import decode,ProtocolError
import test_collaboration_dynamic_reporting as fixture
from test_collaboration_natural import REPO

HEAD="b"*40
TREE="c"*40
SOURCE=b"def boundary(x):\n    return x >= 0\n"
BLOB=hashlib.sha1(b"blob "+str(len(SOURCE)).encode()+b"\0"+SOURCE).hexdigest()


class ReviewTests(unittest.TestCase):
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
    report_tick=fixture.ReportingTests.report_tick
    observed_completion=fixture.ReportingTests.observed_completion
    expire=fixture.ReportingTests.expire

    def peer_report(self,completed=True):
        if completed:
            self.observed_completion()
        else:
            self.expire()
        self.assertTrue(self.report_tick())
        self.assertEqual(len(self.remote.posts),3)

    def setup_review(self,*,corrupt=False,nonregular=False,missing=False):
        self.b.source_review=SourceReview(self.b)
        request=self.b.request
        self.git_reads=[]
        def get(path,body=None):
            if "/git/" not in path:
                return request(path,body)
            self.assertIsNone(body)
            self.git_reads.append(path)
            prefix=f"/repos/{REPO}/git/"
            if path==prefix+"commits/"+HEAD:
                return dict(sha=HEAD,tree={"sha":TREE},parents=[{"sha":"d"*40}]),""
            if path==prefix+"trees/"+TREE+"?recursive=1":
                entry=dict(path="a.py",sha=BLOB,type="blob",mode="120000" if nonregular else "100644")
                return dict(sha=TREE,truncated=False,tree=[] if missing else [entry]),""
            if path==prefix+"blobs/"+BLOB:
                raw=b"bad source" if corrupt else SOURCE
                return dict(sha=BLOB,encoding="base64",size=len(raw),content=base64.b64encode(raw).decode()),""
            raise AssertionError(path)
        self.b.request=get

    def review_tick(self,decision=None,hook=None,cid="review-cid"):
        self.now+=31
        def send(prompt,**kw):
            self.calls.append(prompt)
            if kw["purpose"]!="collaboration.dynamic_source_review":
                return SimpleNamespace(text='{"action":"wait"}',
                    conversation=SimpleNamespace(conversation_id="negotiation-"+str(len(self.calls))))
            self.assertIsNone(kw["conversation"])
            data=json.loads(prompt.split("Data JSON:\n",1)[1])
            self.assertEqual(data["source"]["head_sha"],HEAD)
            self.assertEqual(data["source"]["files"][0]["text"],SOURCE.decode())
            self.assertFalse(data["source"]["tests_executed"])
            self.assertFalse(data["source"]["completion_record_verified"])
            if hook:
                hook()
            d=decision(data) if decision else self.assessment(data)
            return SimpleNamespace(text=json.dumps(d),conversation=SimpleNamespace(conversation_id=cid))
        return self.b.tick(self.control,object(),send,generation=self.gen,owners=self.owners,
                    permitted=lambda:self.control.permits(self.gen))

    def assessment(self,data):
        return dict(evidence_sha256=data["evidence_sha256"],verdict="revise",
                    criteria=[dict(index=0,status="contradicted",reason="Boundary handling is insufficient")],
                    summary="Inspect edge cases before relying on the implementation.")

    def review_row(self):
        with closing(self.b.store.connect()) as db:
            return db.execute("SELECT state,source,assessment FROM dynamic_source_reviews").fetchone()

    def used_b(self):
        with closing(self.b.store.connect()) as db:
            return db.execute("SELECT used FROM dynamic_negotiation").fetchone()[0]

    def test_s01_exact_source_and_local_advisory_review(self):
        self.peer_report()
        self.setup_review()
        used=self.used_b()
        self.assertTrue(self.review_tick())
        state,raw,assessment=self.review_row()
        self.assertEqual(state,"assessed")
        self.assertEqual(decode(raw)["files"][0]["blob_sha"],BLOB)
        self.assertEqual(decode(assessment)["verdict"],"revise")
        self.assertEqual(self.used_b(),used+1)
        self.assertEqual(len(self.git_reads),3)
        self.assertEqual(len(self.remote.posts),3)
        self.assertEqual(self.view(self.b)["commitments"][0]["state"],"reported")
        self.assertFalse(self.view(self.b)["execution_authorized"])
        self.assertIn("source review assessed · revise",self.b.status(42,self.gen))
        self.review_tick()
        self.assertEqual(len(self.git_reads),3)

    def test_s02_invalid_blob_never_reaches_review_model(self):
        self.peer_report()
        self.setup_review(corrupt=True)
        calls=len(self.calls)
        self.assertTrue(self.review_tick())
        self.assertEqual(self.review_row(),("source_unavailable",None,None))
        self.assertEqual(len(self.calls),calls)
        self.assertEqual(len(self.remote.posts),3)

    def test_s03_nonregular_file_and_no_source_fail_closed(self):
        self.peer_report()
        self.setup_review(nonregular=True)
        calls=len(self.calls)
        self.assertTrue(self.review_tick())
        self.assertEqual(self.review_row(),("source_unavailable",None,None))
        self.assertEqual(len(self.calls),calls)
        self.assertEqual(len(self.git_reads),2)

    def test_s04_mismatched_evidence_and_inconsistent_verdict(self):
        self.peer_report()
        self.setup_review()
        def invalid(data):
            d=self.assessment(data)
            d["verdict"]="source_consistent"
            return d
        self.assertTrue(self.review_tick(invalid))
        self.assertEqual(self.review_row()[0],"format_failed")
        self.assertIsNone(self.review_row()[2])

    def test_s05_restart_claimed_review_never_replays(self):
        self.peer_report()
        self.setup_review()
        verified=self.b.scan(self.control,generation=self.gen,owners=self.owners,
                             permitted=lambda:self.control.permits(self.gen))
        q=self.b.source_review.claim(self.gen,self.owners,verified)
        self.assertIsNotNone(q)
        used=self.used_b()
        self.b=self.node("silverwolf")
        self.setup_review()
        self.assertEqual(self.review_row()[0],"interrupted")
        self.assertIsNone(self.b.source_review.claim(self.gen,self.owners,verified))
        self.assertEqual(self.used_b(),used)
        self.assertEqual(self.git_reads,[])

    def test_s06_stop_during_review_discards_assessment(self):
        self.peer_report()
        self.setup_review()
        self.assertTrue(self.review_tick(hook=self.control.stop))
        self.assertEqual(self.review_row()[0],"discarded")
        self.assertIsNone(self.review_row()[2])
        self.assertEqual(len(self.remote.posts),3)

    def test_s07_incomplete_report_does_not_trigger_source_review(self):
        self.peer_report(completed=False)
        self.setup_review()
        self.review_tick()
        self.assertIsNone(self.review_row())
        self.assertEqual(self.git_reads,[])
        self.assertEqual(len(self.remote.posts),3)

    def test_s08_incomplete_route_no_source_acquisition(self):
        self.peer_report()
        self.setup_review()
        self.remote.incomplete=True
        self.assertFalse(self.review_tick())
        self.assertIsNone(self.review_row())
        self.assertEqual(self.git_reads,[])
        self.assertEqual(len(self.remote.posts),3)
