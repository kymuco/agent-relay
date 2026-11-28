"""NA-07.6.3.1: exact-run, bounded failure hints and mission propagation."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agent_control import ControlState
from agent_events import EventJournal
from agent_relay import AgentRelay
from failure_evidence import build_failure_evidence, failure_evidence_record
from github_work import DeveloperReport
from local_codex import WorkState
from local_execution import run_local_tests
from mission_admission import AdmissionFacts
from mission_cognition import review_prompt
from mission_state import MissionPolicy, MissionStore, parse_request
from work_feedback import result_record, context_prompt

SHA = "a"*40
REPO = "owner/repo"
STAMP = "2026-11-29T00:00:00+00:00"
WS = dict(status="prepared",commit_sha=SHA,workspace_id="bot-5-work-1-"+"b"*32,
          reason="",observed_at=STAMP)
RUN = dict(status="failed",commit_sha=SHA,workspace_id=WS["workspace_id"],
           preset="unittest",exit_code=1,tests_run=3,elapsed_ms=12,observed_at=STAMP)
OUTPUT = """======================================================================
FAIL: test_product (test_matrix.MatrixTests.test_product)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "C:/private/secret/test_matrix.py", line 42, in test_product
    self.assertAlmostEqual(secret, actual)
AssertionError: 9.25 != 1.5 within 7 places (7.75 difference)
======================================================================
ERROR: test_shape (test_matrix.MatrixTests.test_shape)
----------------------------------------------------------------------
ValueError: private-message
----------------------------------------------------------------------
Ran 3 tests in 0.01s
FAILED (failures=1, errors=1)
"""


class FailureEvidenceTests(unittest.TestCase):
    def test_structured_unittest_hints_not_raw_output(self):
        evidence = build_failure_evidence(RUN,WS,SHA,OUTPUT)
        self.assertEqual(evidence["capture"],"parsed")
        self.assertEqual(evidence["failures"],[
            dict(test_id="test_matrix.MatrixTests.test_product",kind="failure",
                 exception="AssertionError",detail="numeric_comparison"),
            dict(test_id="test_matrix.MatrixTests.test_shape",kind="error",
                 exception="ValueError",detail="exception")])
        raw = json.dumps(evidence)
        for prohibited in ("private-message","C:/private","9.25","self.assertAlmostEqual","Traceback"):
            self.assertNotIn(prohibited,raw)
        self.assertEqual(failure_evidence_record(evidence,RUN,WS,SHA),evidence)

    def test_pytest_parameters_and_messages_not_retained(self):
        run = dict(RUN,preset="pytest")
        value = build_failure_evidence(run,WS,SHA,
            "FAILED tests/test_matrix.py::TestMatrix::test_mul[secret-param] - AssertionError: 2 != 3\n"
            "ERROR tests/test_matrix.py::test_shape - ValueError: private-message")
        self.assertEqual(value["capture"],"parsed")
        self.assertEqual(len(value["failures"]),2)
        self.assertEqual(value["failures"][0]["test_id"],"tests/test_matrix.py::TestMatrix::test_mul")
        self.assertNotIn("secret-param",json.dumps(value))
        self.assertNotIn("private-message",json.dumps(value))

    def test_known_secret_and_unstructured_text_omitted(self):
        with patch.dict(os.environ,{"TEST_SECRET_TOKEN":"SecretValue123"}):
            value = build_failure_evidence(RUN,WS,SHA,
                "FAIL: test_x (test_matrix.SecretValue123.test_x)\nAssertionError: private")
            self.assertEqual(value["capture"],"unparsed")
            self.assertEqual(value["failures"],[])
        self.assertEqual(build_failure_evidence(RUN,WS,SHA,"not a traceback")["capture"],"unparsed")

    def test_bounds_dedup_and_no_output(self):
        output = "".join(f"FAIL: test_{n} (mod.Tests.test_{n})\nAssertionError: x\n" for n in range(20))
        value = build_failure_evidence(RUN,WS,SHA,output)
        self.assertEqual(len(value["failures"]),8)
        self.assertEqual(build_failure_evidence(RUN,WS,SHA,"")["capture"],"not_captured")
        self.assertIsNone(build_failure_evidence(dict(RUN,status="passed",exit_code=0),WS,SHA,OUTPUT))

    def test_exact_execution_identity_and_no_untrusted_extra(self):
        value = build_failure_evidence(RUN,WS,SHA,OUTPUT)
        for key,other in (("commit_sha","c"*40),("workspace_id","wrong"),("preset","pytest"),
                          ("observed_at","2026-11-29T01:00:00+00:00"),("exit_code",5),
                          ("tests_run",4),("status","passed")):
            with self.subTest(key=key):
                self.assertIsNone(failure_evidence_record(dict(value,**{key:other}),RUN,WS,SHA))
        self.assertNotIn("raw_output",failure_evidence_record(dict(value,raw_output="secret"),RUN,WS,SHA))
        bad = dict(value,failures=[dict(value["failures"][0],test_id="/tmp/private")])
        self.assertIsNone(failure_evidence_record(bad,RUN,WS,SHA))
        bad = dict(value,failures=[dict(value["failures"][0],exception="secret")])
        self.assertIsNone(failure_evidence_record(bad,RUN,WS,SHA))

    def test_real_runner_failure_observation(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp).resolve()
            (p/"test_example.py").write_text(
                "import unittest\nclass Tests(unittest.TestCase):\n"
                "    def test_product(self): self.assertAlmostEqual(9.25, 1.5)\n",encoding="utf-8")
            output = []
            with patch("local_execution.verify_prepared_workspace",return_value=p), \
                    patch.dict(os.environ,{"WORK_PYTHON":""}):
                run = run_local_tests(p,p,REPO,SHA,WS,"unittest",timeout=10,
                                      permitted=lambda:True,failure_output=output)
            self.assertEqual(run["status"],"failed")
            value = build_failure_evidence(run,WS,SHA,output[-1])
            self.assertEqual(value["capture"],"parsed")
            self.assertEqual(value["failures"][0]["test_id"],"test_example.Tests.test_product")
            self.assertEqual(value["failures"][0]["exception"],"AssertionError")

    def test_legacy_evidence_remains_missing(self):
        result = dict(developer_status="ready",repository=REPO,branch="branch",commit_sha=SHA,
                      remote_verified=True,workspace=WS,execution=RUN)
        self.assertNotIn("failure_evidence",result_record(result,0))


class MissionFailurePropagationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.journal = EventJournal(self.root/"events.sqlite3","bot-5")
        self.store = MissionStore(self.journal,clock=lambda:10000)
        self.policy = MissionPolicy(frozenset({10}),{"demo":REPO},-123,0,True)
        m = self.store.create(parse_request("demo 60 10 3 12 | CLI | tests pass"),
            owner_user_id=10,message_id=1,policy=self.policy,arm_cognition=True,
            admission_preview=True,execution_grant=True,arm_review=True)
        self.mid = m["mission_id"]
        self.store.claim_cognition(self.policy)
        self.store.finish_cognition(self.mid,self.policy,decision={
            "action":"propose_task","reason":"First","task":"Implement CLI"})
        d = self.store.reserve_dispatch(self.policy,AdmissionFacts(True,False,{"status":"idle"}))["dispatch"]
        self.branch = d["branch"]
        self.work = WorkState(str(self.root/"work.json"),event_journal=self.journal)
        self.wid = self.work.start("demo",repository=REPO,branch=self.branch,mission_id=self.mid)
        self.store.bind_dispatch(self.mid,self.branch,self.wid)

    def test_host_runner_to_event_to_review_no_second_worker(self):
        host = Mock()
        host.missions,host.work = self.store,self.work
        host.control = ControlState(str(self.root/"control.json"))
        host._run_permitted.return_value = True
        host._mission_policy.return_value = self.policy
        host.work_repos = {"demo":REPO}
        host.work_projects = {"demo":self.root}
        host._verification_capabilities.return_value = {"local_presets":["unittest"],"cloud_ci":False}
        host.progress = None
        host.bot_id = 5
        host.config.chat_id = -123
        host.config.work_ci_verify = False
        host.config.work_timeout_seconds = 30
        host.local_tests = {"demo":"unittest"}
        host.workspace_root = self.root
        host.diagnostic_projects = host.feedback_projects = host.artifact_projects = set()
        host._background.run.return_value = DeveloperReport("ready",REPO,self.branch,SHA,"report",
            {"route":"local","reason":"tests","preset":"unittest"},[])
        def failed_runner(*args,**kwargs):
            kwargs["failure_output"].append(OUTPUT)
            return RUN
        with patch("agent_relay.verify_remote_branch",return_value=True), \
             patch("agent_relay.prepare_workspace",return_value=WS), \
             patch("agent_relay.run_local_tests",side_effect=failed_runner) as runner, \
             patch("agent_relay.diagnose_local_failure") as codex:
            AgentRelay._run_github_work(host,(self.wid,"demo","CLI"),0,branch=self.branch,
                human_request="CLI",delegation="direct",mission_id=self.mid)
        runner.assert_called_once()
        codex.assert_not_called()
        snap = self.work.feedback_snapshot(self.wid)
        self.assertEqual(snap["status"],"needs_review")
        self.assertEqual(snap["result"]["failure_evidence"]["capture"],"parsed")
        self.assertNotIn("private-message",json.dumps(snap))
        self.store.finish_dispatch(self.mid,work_status="needs_review")
        self.assertEqual(self.store.collect_results(lambda _:None),1)
        restarted = MissionStore(self.journal,clock=lambda:10000)
        m = restarted.claim_review(self.policy)
        failure = m["work_result"]["result"]["failure_evidence"]
        self.assertEqual(failure,snap["result"]["failure_evidence"])
        prompt = review_prompt(m,"Ragna")
        self.assertIn("test_matrix.MatrixTests.test_product",prompt)
        self.assertIn("numeric_comparison",prompt)
        self.assertNotIn("private-message",prompt)
        self.assertIn("not a reason by itself to escalate",prompt)
        self.assertEqual(m["used_tasks"],1)
        self.assertEqual(m["used_worker_turns"],1)
        self.assertEqual(m["used_decisions"],2)
        self.assertIsNone(restarted.reserve_dispatch(self.policy,AdmissionFacts(True,False,{"status":"idle"})))
        self.assertNotIn("failure_evidence",context_prompt([snap],{"demo":REPO}))
