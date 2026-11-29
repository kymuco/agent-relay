"""Bounded observations from the trusted unittest launcher.

Tests execute repository code in the same interpreter. This is instrumentation,
not an isolated or tamper-proof attestation. Never persist arbitrary output.
"""
from __future__ import annotations
import hashlib
import json
import re

MAX_TESTS=256
MAX_ID=200
OUTCOMES=("passed","failed","error","skipped","expected_failure","unexpected_success")
MARKER=re.compile(rb"(?m)^AGENTRELAY_TEST_DETAILS:([^\r\n]{1,100000})\r?$")
ID=re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.]{0,199}")

LAUNCHER="""import os, sys, unittest, json
sys.path.insert(0, os.getcwd())
class RecordingResult(unittest.TextTestResult):
    def __init__(self,*a,**kw):
        super().__init__(*a,**kw)
        self.rows = {}
        self.invalid = False
    def startTest(self,test):
        super().startTest(test)
        name = test.id()
        if name in self.rows or len(self.rows) >= 256:
            self.invalid = True
        else:
            self.rows[name] = None
    def record(self,test,outcome):
        name = getattr(test,'test_case',test).id()
        if name not in self.rows:
            self.invalid = True
            return
        rank = {None:0,'passed':1,'skipped':2,'expected_failure':3,
                'unexpected_success':4,'failed':5,'error':6}
        if rank[outcome] > rank[self.rows[name]]:
            self.rows[name] = outcome
    def addSuccess(self,test):
        super().addSuccess(test)
        self.record(test,'passed')
    def addFailure(self,test,err):
        super().addFailure(test,err)
        self.record(test,'failed')
    def addError(self,test,err):
        super().addError(test,err)
        self.record(test,'error')
    def addSkip(self,test,reason):
        super().addSkip(test,reason)
        self.record(test,'skipped')
    def addExpectedFailure(self,test,err):
        super().addExpectedFailure(test,err)
        self.record(test,'expected_failure')
    def addUnexpectedSuccess(self,test):
        super().addUnexpectedSuccess(test)
        self.record(test,'unexpected_success')
    def addSubTest(self,test,subtest,err):
        super().addSubTest(test,subtest,err)
        if err is not None:
            self.record(test,'failed' if issubclass(err[0],test.failureException) else 'error')
suite = unittest.defaultTestLoader.discover('.')
result = unittest.TextTestRunner(verbosity=1,resultclass=RecordingResult).run(suite)
if not result.invalid and len(result.rows) == result.testsRun and all(result.rows.values()):
    print('AGENTRELAY_TEST_DETAILS:'+json.dumps(
        [{'test_id':k,'outcome':v} for k,v in result.rows.items()],
        ensure_ascii=True,separators=(',',':')),flush=True)
print('AGENTRELAY_UNITTEST_RESULT:%d:%d' % (result.testsRun, int(result.wasSuccessful())), flush=True)
sys.exit(5 if result.testsRun == 0 else 0 if result.wasSuccessful() else 1)
"""


def _digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,
        separators=(",",":")).encode("utf-8")).hexdigest()


def normalize_rows(rows,execution):
    if (not isinstance(rows,list) or not 1<=len(rows)<=MAX_TESTS
            or execution.get("preset")!="unittest" or execution.get("tests_run")!=len(rows)
            or execution.get("status") not in ("passed","failed")):
        return None
    counts={k:0 for k in OUTCOMES}
    seen=set()
    clean=[]
    for r in rows:
        if (not isinstance(r,dict) or set(r)!={"test_id","outcome"}
                or not isinstance(r["test_id"],str) or not ID.fullmatch(r["test_id"])
                or r["test_id"] in seen or not isinstance(r["outcome"],str)
                or r["outcome"] not in OUTCOMES):
            return None
        seen.add(r["test_id"])
        counts[r["outcome"]]+=1
        clean.append(dict(r))
    bad=counts["failed"]+counts["error"]+counts["unexpected_success"]
    if ((execution["status"]=="passed")!=(bad==0)
            or execution.get("exit_code")!=(1 if bad else 0)):
        return None
    body=dict(schema_version=1,commit_sha=execution["commit_sha"],
        workspace_id=execution["workspace_id"],execution_sha256=_digest(execution),
        counts=counts,tests=clean,coverage="complete_started_tests",
        provenance="host_unittest_callbacks")
    return {**body,"details_sha256":_digest(body)}


def from_output(raw,execution):
    try:
        matches=MARKER.findall(raw)
        if len(matches)!=1:
            return None
        return normalize_rows(json.loads(matches[0]),execution)
    except (ValueError,TypeError,KeyError,RecursionError):
        return None


def validate(value,execution):
    if not isinstance(value,dict):
        return None
    expected=normalize_rows(value.get("tests"),execution)
    return expected if expected is not None and expected==value else None
