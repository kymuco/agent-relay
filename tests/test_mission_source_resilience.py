"""Source read recovery preserves failed history and fences stale returns."""
import base64
import io
import json
import unittest
from urllib.error import HTTPError, URLError
from unittest.mock import patch, Mock

from mission_source_evidence import read_blob,git_blob,BlobReadError,_http_failure
from mission_state import MissionStore
import test_mission_auto_evidence as fixture


class SourceRecoveryTests(unittest.TestCase):
    setUp=fixture.AutoEvidenceTests.setUp
    prepare=fixture.AutoEvidenceTests.prepare
    source_cp=fixture.AutoEvidenceTests.source_cp
    source_observation=fixture.AutoEvidenceTests.source_observation
    _test_cp=fixture.AutoEvidenceTests._test_cp
    _test_observation=fixture.AutoEvidenceTests._test_observation
    claim=fixture.AutoEvidenceTests.claim
    lane=fixture.AutoEvidenceTests.lane

    def recover(self,owner=None,message=99601):
        m=self.store.latest(self.policy)
        return self.store.claim_source_recovery(m["mission_id"],
            owner_user_id=m["owner_user_id"] if owner is None else owner,
            message_id=message,policy=self.policy,projects={"demo"})

    def fail(self,reason="blob_unavailable"):
        m=self.prepare()
        self.assertEqual(self.claim("source"),self.sc)
        self.assertTrue(self.store.finish_source_evidence(self.sc,self.policy,projects={"demo"},reason=reason))
        return m

    def test_legacy_failure_owner_recovery_and_stale_return(self):
        before=self.fail()
        old=self.store.latest(self.policy)["source_evidence"][0]
        self.assertIsNone(self.recover(owner=-1))
        self.assertIsNone(self.recover(message=before["message_id"]))
        self.assertEqual(self.recover(),self.sc)
        self.assertIsNone(self.recover(message=99602))
        self.assertFalse(self.store.finish_source_evidence(self.sc,self.policy,projects={"demo"},
            claim_message_id=before["message_id"],observation=self.source_observation(self.sc)))
        self.assertTrue(self.store.finish_source_evidence(self.sc,self.policy,projects={"demo"},
            claim_message_id=99601,observation=self.source_observation(self.sc)))
        m=self.store.latest(self.policy)
        self.assertEqual(m["source_recovery"]["prior"],old)
        self.assertEqual(m["source_evidence"][0]["state"],"observed")
        self.assertEqual(m["task_ledger"],before["task_ledger"])
        self.assertEqual(m["used_decisions"],before["used_decisions"])
        self.assertEqual(self.lane(),"scope")
        reopened=MissionStore(self.store.journal,clock=self.store.clock)
        self.assertEqual(reopened.latest(self.policy)["source_recovery"],m["source_recovery"])

    def test_permanent_failure_denied(self):
        self.fail("blob_invalid")
        self.assertIsNone(self.recover())

    def test_expiry_denied(self):
        m=self.fail()
        self.now=m["expires_at"]
        self.assertIsNone(self.recover())

    def test_restart_interrupts_recovery_no_replay(self):
        self.fail()
        self.assertEqual(self.recover(),self.sc)
        self.store.recover_source_evidence()
        self.assertEqual(self.store.latest(self.policy)["source_evidence"][0]["state"],"interrupted")
        self.assertIsNone(self.recover(message=99602))
        self.assertIsNone(self.lane())

    def test_audit_reserves_one_attempt_and_respects_rate_delay(self):
        m=self.prepare()
        self.assertEqual(self.claim("source"),self.sc)
        blob=self.sc["paths"][0]["git_blob_sha"]
        def audit(n,outcome=None,next_at=None):
            return self.store.audit_source_read(self.sc,self.policy,message_id=m["message_id"],
                blob=blob,attempt=n,outcome=outcome,http_status=429 if outcome else None,next_at=next_at)
        self.assertTrue(audit(1))
        self.assertFalse(audit(1))
        self.assertFalse(audit(2))
        self.assertTrue(audit(1,"blob_rate_limited",self.now+60))
        self.assertFalse(audit(2))
        self.assertTrue(self.store.finish_source_evidence(self.sc,self.policy,projects={"demo"},reason="blob_rate_limited"))
        self.assertIsNone(self.recover())
        self.now+=61
        self.assertEqual(self.recover(),self.sc)
        self.assertEqual(len(self.store.latest(self.policy)["source_reads"]),1)


class BlobTransportTests(unittest.TestCase):
    def error(self,code,headers=None):
        return HTTPError("https://api.github.com",code,"fixture",headers or {},io.BytesIO())

    def response(self,raw,sha):
        r=Mock()
        r.status=200
        r.read.return_value=json.dumps(dict(sha=sha,encoding="base64",size=len(raw),
            content=base64.b64encode(raw).decode())).encode()
        r.__enter__=Mock(return_value=r)
        r.__exit__=Mock(return_value=False)
        return r

    def test_transient_retry_and_success(self):
        raw=b"abc"
        sha=git_blob(raw)
        audit=Mock(return_value=True)
        with patch("mission_source_evidence.build_opener") as opener, \
             patch("mission_source_evidence._wait",return_value=True):
            opener.return_value.open.side_effect=[self.error(503),self.response(raw,sha)]
            self.assertEqual(read_blob("a/b",sha,permitted=lambda:True,audit=audit),raw)
            self.assertEqual(opener.return_value.open.call_count,2)
        self.assertEqual(audit.call_args_list[1].args[2:4],("blob_server_error",503))
        self.assertEqual(audit.call_args_list[-1].args[2:4],("observed",200))

    def test_rate_limit_long_delay_no_retry(self):
        with patch("mission_source_evidence.build_opener") as opener, \
             patch("mission_source_evidence._wait") as wait:
            opener.return_value.open.side_effect=self.error(403,{"X-RateLimit-Remaining":"0","Retry-After":"600"})
            with self.assertRaisesRegex(BlobReadError,"blob_rate_limited"):
                read_blob("a/b","a"*40,permitted=lambda:True)
            wait.assert_not_called()
            self.assertEqual(opener.return_value.open.call_count,1)

    def test_auth_and_invalid_hash_not_retried(self):
        for value,reason in ((self.error(401),"blob_http_denied"),
                             (self.response(b"bad","a"*40),"blob_invalid")):
            with patch("mission_source_evidence.build_opener") as opener:
                if isinstance(value,HTTPError):
                    opener.return_value.open.side_effect=value
                else:
                    opener.return_value.open.return_value=value
                with self.assertRaisesRegex(BlobReadError,reason):
                    read_blob("a/b","a"*40,permitted=lambda:True)
                self.assertEqual(opener.return_value.open.call_count,1)

    def test_network_attempt_ceiling(self):
        with patch("mission_source_evidence.build_opener") as opener, \
             patch("mission_source_evidence._wait",return_value=True):
            opener.return_value.open.side_effect=URLError("fixture")
            with self.assertRaisesRegex(BlobReadError,"blob_network"):
                read_blob("a/b","a"*40,permitted=lambda:True)
            self.assertEqual(opener.return_value.open.call_count,3)
