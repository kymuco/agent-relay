"""Shared evidence projection and independent Git delta: controlled I/O."""
from copy import deepcopy
import json
from unittest.mock import patch
import unittest

from collaboration_dynamic_evidence import SCHEMA,project,rows,inspect_delta,valid_descriptor
from collaboration_dynamic_reporting import report_payload
from collaboration_dynamic_review import parse_assessment,evidence
from collaboration_commitments import event,SCHEMA as OBJECTIVE_SCHEMA
from collaboration_protocol import manifest_digest,ProtocolError,new_id
from test_collaboration_dynamic_review import HEAD,TREE,SOURCE,BLOB
from test_collaboration_natural import REPO
import test_collaboration_dynamic_review as fixture

PARENT="d"*40
PARENT_TREE="e"*40
AFTER={"a.py":["blob","100644",BLOB]}
BEFORE={}
CHANGES=rows(BEFORE,AFTER)


def descriptor():
    return dict(schema=SCHEMA,parent_sha=PARENT,parent_tree=PARENT_TREE,head_tree=TREE,
        changed_paths=["a.py"],delta_sha256=manifest_digest(CHANGES),
        scope_observation_sha256="f"*64,test_observation_sha256="1"*64)


class EvidenceTests(unittest.TestCase):
    def test_e01_redacted_projection_from_current_native_bundles(self):
        origin={"paths":["a.py"],"dynamic":{"owner":42}}
        m=dict(status="completed",shared_origin=origin,max_tasks=1,used_tasks=1,
               integration=dict(head_sha=HEAD,initial_base_sha=PARENT,base_tree=PARENT_TREE))
        cp=dict(commit_sha=HEAD,parent_sha=PARENT,parent_tree=PARENT_TREE,commit_tree=TREE)
        scope=dict(observation_sha256="f"*64,observation=dict(changed_paths=["a.py"],
                   commits=[dict(parent_sha=PARENT,commit_sha=HEAD,changes=CHANGES)]))
        test=dict(request={"commit_sha":HEAD},observation_sha256="1"*64)
        with patch("mission_regression.candidates",return_value=[cp]),patch(
                "mission_scope_evidence.current_bundle",return_value=scope),patch(
                "mission_test_evidence.current_bundle",return_value=test):
            d=project(m,origin)
            self.assertEqual(d,descriptor())
            self.assertNotIn("owner",json.dumps(d))
            self.assertNotIn("source",d)
            scope["observation"]["changed_paths"]=["other.py"]
            self.assertIsNone(project(m,origin))
            scope["observation"]["changed_paths"]=["a.py"]
            cp["parent_sha"]="9"*40
            self.assertIsNone(project(m,origin))

    def test_e02_legacy_and_extended_wire_validation(self):
        m=dict(schema=OBJECTIVE_SCHEMA,id=new_id(),repository=REPO,repository_id=99,
               participants=["ragna","silverwolf"],goal="Improve stability",criteria=["Check"],
               paths=["a.py"],created_at=1000,deadline=2000,max_commitments=6,max_events=30)
        result=dict(status="completed",head_sha=HEAD,completion_sha256="2"*64)
        p=report_payload(result)
        self.assertNotIn("evidence",p)
        event(m,new_id(),"ragna","report",previous=new_id(),payload=p)
        p=report_payload({**result,"evidence":descriptor()})
        self.assertEqual(p["evidence"],descriptor())
        event(m,new_id(),"ragna","report",previous=new_id(),payload=p)
        for field,value in (("parent_sha",HEAD),("changed_paths",["a.py","a.py"]),
                            ("scope_observation_sha256","invalid"),("head_tree",PARENT_TREE)):
            bad={**p,"evidence":{**p["evidence"],field:value}}
            with self.subTest(field=field),self.assertRaises(ProtocolError):
                event(m,new_id(),"ragna","report",previous=new_id(),payload=bad)
        with self.assertRaises(ProtocolError):
            event(m,new_id(),"ragna","report",previous=new_id(),payload={**p,"status":"unknown"})

    def test_e03_independent_delta_detects_scope_and_digest_mismatch(self):
        class Git:
            def commit(self,sha):
                if sha!=PARENT:
                    raise AssertionError(sha)
                return PARENT_TREE,[]
            def tree(self,sha):
                if sha!=PARENT_TREE:
                    raise AssertionError(sha)
                return BEFORE
        q=dict(offer={"paths":["a.py"]},report={"head_sha":HEAD,"evidence":descriptor()})
        git=Git()
        v=inspect_delta(git,q,TREE,[PARENT],AFTER)
        self.assertEqual(v["state"],"matched_declared_parent")
        self.assertTrue(v["scope_verified"])
        self.assertFalse(v["original_base_authority_verified"])
        self.assertFalse(v["test_observation_verified"])
        self.assertEqual(inspect_delta(git,q,TREE,["9"*40],AFTER)["state"],"lineage_mismatch")
        outside={**AFTER,"extra.py":["blob","100644","a"*40]}
        v=inspect_delta(git,q,TREE,[PARENT],outside)
        self.assertEqual(v["state"],"scope_violation")
        self.assertEqual(v["outside_sample"],["extra.py"])
        q["report"]["evidence"]["delta_sha256"]="3"*64
        self.assertEqual(inspect_delta(git,q,TREE,[PARENT],AFTER)["state"],"delta_mismatch")

    def test_e04_model_cannot_override_structural_conflict(self):
        q={"offer":{"criteria":["Boundary"]}}
        source={"declared_delta":{"state":"scope_violation","scope_verified":False}}
        d=dict(evidence_sha256=manifest_digest(source),verdict="source_consistent",
               criteria=[dict(index=0,status="supported_by_source",reason="Looks fine")],summary="Fine")
        with self.assertRaisesRegex(ProtocolError,"dynamic_review_structural_conflict"):
            parse_assessment(json.dumps(d),q,source)
        d.update(verdict="unknown",criteria=[dict(index=0,status="unknown",reason="Outside scope")])
        self.assertEqual(parse_assessment(json.dumps(d),q,source),d)


class EvidenceTransportTests(unittest.TestCase):
    setUp=fixture.ReviewTests.setUp
    node=fixture.ReviewTests.node
    tick=fixture.ReviewTests.tick
    accept=fixture.ReviewTests.accept
    view=fixture.ReviewTests.view
    setup_bridge=fixture.ReviewTests.setup_bridge
    offer_dev=fixture.ReviewTests.offer_dev
    accepted=fixture.ReviewTests.accepted
    enable=fixture.ReviewTests.enable
    step=fixture.ReviewTests.step
    latest=fixture.ReviewTests.latest
    rows=fixture.ReviewTests.rows
    start_native=fixture.ReviewTests.start_native
    report_tick=fixture.ReviewTests.report_tick
    observed_completion=fixture.ReviewTests.observed_completion
    setup_review=fixture.ReviewTests.setup_review
    review_tick=fixture.ReviewTests.review_tick
    assessment=fixture.ReviewTests.assessment
    review_row=fixture.ReviewTests.review_row

    def test_e05_extended_report_and_independent_full_delta(self):
        # A controlled terminal observation and projected descriptor, not
        # an actual native worker/test execution.
        with patch("collaboration_dynamic_evidence.project",return_value=descriptor()):
            self.observed_completion()
        self.assertTrue(self.report_tick())
        self.setup_review()
        original=self.b.request
        def request(path,body=None):
            self.assertIsNone(body)
            if path==f"/repos/{REPO}/git/commits/{PARENT}":
                return dict(sha=PARENT,tree={"sha":PARENT_TREE},parents=[]),""
            if path==f"/repos/{REPO}/git/trees/{PARENT_TREE}?recursive=1":
                return dict(sha=PARENT_TREE,truncated=False,tree=[]),""
            return original(path,body)
        self.b.request=request
        self.assertTrue(self.review_tick())
        state,raw,assessment=self.review_row()
        self.assertEqual(state,"assessed")
        source=__import__("collaboration_protocol").decode(raw)
        self.assertTrue(source["scope_verified"])
        self.assertFalse(source["base_verified"])
        self.assertFalse(source["tests_executed"])
        self.assertFalse(source["completion_record_verified"])
        self.assertEqual(source["declared_delta"]["state"],"matched_declared_parent")
        self.assertEqual(self.view(self.b)["commitments"][0]["report"]["evidence"],descriptor())
        self.assertFalse(self.view(self.b)["execution_authorized"])
        self.assertEqual(len(self.remote.posts),3)
