"""Read recovery regressions; no actual GitHub, network, sleep or mutation."""
import io
import json
import ssl
import subprocess
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.request import Request

from artifact_registry import _tree_entries
from feedback_loop import read_commit_identity
from github_verification_read import read_json, retry_branch_check
from mission_snapshot import read_head

REPO = "owner/repo"
SHA = "a"*40
TREE = "b"*40
PARENT = "c"*40
BRANCH = "agentrelay/bot-5/mission-test"


def response(data):
    return io.BytesIO(json.dumps(data).encode("utf-8"))


def http(code, headers=None):
    return HTTPError("https://api.github.com/hidden", code, "private detail",
                     headers or {}, io.BytesIO(b"private body"))


class ReadRecoveryTests(TestCase):
    def setUp(self):
        self.request=Request("https://api.github.com/repos/owner/repo/git/commits/"+SHA,
                             method="GET",headers={"Authorization":"Bearer fixture-secret"})
        self.opener=Mock()
        self.permitted=Mock(return_value=True)
        self.sleep=self.enterContext(patch("github_verification_read.time.sleep"))

    def read(self):
        return read_json(self.request,opener=lambda:self.opener,max_bytes=4096,
                         permitted=self.permitted,stage="commit_identity")

    def test_transport_and_http_recover_identical_read(self):
        self.opener.open.side_effect=[URLError("private"),http(503),response({"ok":True})]
        self.assertEqual(self.read(),{"ok":True})
        self.assertEqual(self.opener.open.call_count,3)
        for call in self.opener.open.call_args_list:
            self.assertIs(call.args[0],self.request)
            self.assertEqual(call.kwargs,{"timeout":8})

    def test_exhaustion_is_unknown_not_success(self):
        self.opener.open.side_effect=TimeoutError("private")
        self.assertIsNone(self.read())
        self.assertEqual(self.opener.open.call_count,3)

    def test_permanent_http_and_long_retry_after_not_retried(self):
        for err in (http(401),http(403),http(404),http(429,{"Retry-After":"60"}),
                    http(403,{"Retry-After":"1","X-RateLimit-Remaining":"0"})):
            with self.subTest(code=err.code):
                self.opener.reset_mock()
                self.opener.open.side_effect=err
                self.assertIsNone(self.read())
                self.assertEqual(self.opener.open.call_count,1)

    def test_short_explicit_rate_limit_retry(self):
        self.opener.open.side_effect=[http(429,{"Retry-After":"3"}),response({"ok":True})]
        self.assertEqual(self.read(),{"ok":True})
        self.assertEqual(sum(x.args[0] for x in self.sleep.call_args_list),3)

    def test_invalid_json_payload_and_tls_not_retried(self):
        for result in (io.BytesIO(b"not json"),response([]),io.BytesIO(b"x"*4097)):
            self.opener.reset_mock()
            self.opener.open.side_effect=None
            self.opener.open.return_value=result
            self.assertIsNone(self.read())
            self.assertEqual(self.opener.open.call_count,1)
        self.opener.reset_mock()
        self.opener.open.side_effect=URLError(ssl.SSLCertVerificationError("private"))
        self.assertIsNone(self.read())
        self.assertEqual(self.opener.open.call_count,1)

    def test_revocation_during_backoff_stops_recovery(self):
        self.opener.open.side_effect=URLError("private")
        self.sleep.side_effect=lambda _:setattr(self.permitted,"return_value",False)
        self.assertIsNone(self.read())
        self.assertEqual(self.opener.open.call_count,1)

    def test_revocation_after_response_rejects_evidence(self):
        def revoked(*args,**kwargs):
            self.permitted.return_value=False
            return response({"ok":True})
        self.opener.open.side_effect=revoked
        self.assertIsNone(self.read())
        self.assertEqual(self.opener.open.call_count,1)

    def test_non_read_request_rejected_without_io(self):
        self.request.method="POST"
        with self.assertRaises(ValueError):
            self.read()
        self.opener.open.assert_not_called()

    def test_logs_do_not_expose_credentials_or_provider_text(self):
        self.opener.open.side_effect=[URLError("private provider text"),response({"ok":True})]
        with self.assertLogs("agentrelay",level="INFO") as log:
            self.assertEqual(self.read(),{"ok":True})
        out=" ".join(log.output)
        self.assertIn("transport_unavailable",out)
        self.assertIn("recovered",out)
        for secret in ("fixture-secret","private provider text","owner/repo"):
            self.assertNotIn(secret,out)


class AdapterRecoveryTests(TestCase):
    def setUp(self):
        self.enterContext(patch("github_verification_read.time.sleep"))

    def test_commit_identity_recovers_but_wrong_sha_does_not(self):
        with patch("feedback_loop.build_opener") as factory:
            get=factory.return_value.open
            data=dict(sha=SHA,tree={"sha":TREE},parents=[{"sha":PARENT}])
            get.side_effect=[URLError("temporary"),response(data)]
            self.assertEqual(read_commit_identity(REPO,SHA,permitted=lambda:True),
                             dict(sha=SHA,tree=TREE,parents=[PARENT]))
            self.assertEqual(get.call_count,2)
            get.reset_mock()
            get.side_effect=[response({**data,"sha":PARENT})]
            self.assertIsNone(read_commit_identity(REPO,SHA,permitted=lambda:True))
            self.assertEqual(get.call_count,1)

    def test_tree_recovers_but_truncated_tree_does_not(self):
        with patch("artifact_registry.build_opener") as factory:
            get=factory.return_value.open
            data=dict(sha=TREE,truncated=False,tree=[])
            get.side_effect=[http(502),response(data)]
            self.assertEqual(_tree_entries(REPO,TREE,permitted=lambda:True),{})
            self.assertEqual(get.call_count,2)
            get.reset_mock()
            get.side_effect=[response({**data,"truncated":True})]
            self.assertIsNone(_tree_entries(REPO,TREE,permitted=lambda:True))
            self.assertEqual(get.call_count,1)

    def test_head_recovers_but_wrong_ref_does_not(self):
        with patch("mission_snapshot.build_opener") as factory:
            get=factory.return_value.open
            data=dict(ref="refs/heads/"+BRANCH,object=dict(type="commit",sha=SHA))
            get.side_effect=[TimeoutError(),response(data)]
            self.assertEqual(read_head(REPO,BRANCH,permitted=lambda:True),SHA)
            self.assertEqual(get.call_count,2)
            get.reset_mock()
            get.side_effect=[response({**data,"ref":"refs/heads/other"})]
            self.assertIsNone(read_head(REPO,BRANCH,permitted=lambda:True))
            self.assertEqual(get.call_count,1)

    def test_git_command_retry_not_mismatch(self):
        check=Mock(side_effect=[subprocess.TimeoutExpired("git",30),True])
        self.assertTrue(retry_branch_check(check,permitted=lambda:True))
        self.assertEqual(check.call_count,2)
        check=Mock(return_value=False)
        self.assertFalse(retry_branch_check(check,permitted=lambda:True))
        check.assert_called_once()
        check=Mock(side_effect=ValueError("origin mismatch"))
        with self.assertRaises(ValueError):
            retry_branch_check(check,permitted=lambda:True)
        check.assert_called_once()

    def test_git_stop_prevents_second_read(self):
        permit=Mock(return_value=True)
        check=Mock(side_effect=RuntimeError("git verification command failed"))
        with patch("github_verification_read.time.sleep",
                   side_effect=lambda _:setattr(permit,"return_value",False)):
            with self.assertRaises(RuntimeError):
                retry_branch_check(check,permitted=permit)
        check.assert_called_once()
