"""SEC-02e4: cross-layer regression tests using only offline transports.

Real mission/protocol replica, per-gate local policy, remote fence, SQLite
ledger and GitHub adapter. A GraphQL query uses HTTP POST too: count actual
mutation documents separately from read-only queries. No live credentials,
network mutations, model calls, or claims of OS-level isolation.
"""
import json
from unittest import TestCase
from unittest.mock import patch
from dataclasses import asdict

from capability_gateway import parse_request
from collaboration_protocol import manifest_digest
from gateway_ledger import GatewayLedger
from gateway_remote_authority import RemoteAuthority, FRESH_SECONDS
from github_gateway_mutation import GitHubMutationAdapter, CREATE, COMMIT
from github_gateway_read import SCOPE, FileFact, Preflight, oid
from mission_gateway import MissionGateway
from project_commitment_execution import allowed_in_transaction
from test_github_gateway_read import FakeOpener
import test_mission_gateway as shared
import test_mission_gateway_loop as developer


class GatewayCrossLayerTests(TestCase):
    def setUp(self):
        self.f = shared.MissionGatewayTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.t = 0
        self.remote = RemoteAuthority(self.f.host, monotonic=lambda: self.t)
        self.bridge = self.new_bridge(self.f.ledger)
        self.b = self.bridge.claim(self.f.mid, self.f.wid, 99,
                                   self.policy(), enabled=True)
        self.assertIsNotNone(self.b)
        self.g = self.b.grant
        self.identity = dict(id="R_fixture", databaseId=99,
                             nameWithOwner=self.g.repository)
        self.target = dict(__typename="Commit", oid=self.g.base_sha,
                           tree=dict(oid=self.b.base_tree))
        self.ref = dict(id="REF_fixture", name=self.g.branch,
                        prefix="refs/heads/", target=self.target)

    def policy(self):
        return self.f.host._mission_policy(self.f.f.gen)

    def new_bridge(self, ledger):
        return MissionGateway(self.f.store, ledger,
            local_guard=lambda db, origin, policy, now: allowed_in_transaction(
                db, getattr(self.f.host, "project_shared_direction", None),
                origin, policy, now),
            remote_guard=self.remote.refresh)

    def scope(self, ref=None, **kw):
        return dict(data=dict(repository={**self.identity,
            "defaultBranchRef": {"name": "main"}, "base": self.target,
            "ref": ref, **kw}))

    def receipt(self, rid="1"*32):
        return dict(data=dict(createRef=dict(clientMutationId=rid,
            ref={**self.ref, "repository": self.identity})))

    def adapter(self, *responses):
        self.opener = FakeOpener(responses)
        return GitHubMutationAdapter("x"*32, opener=self.opener)

    def queries(self):
        return [body["query"] for _, body in self.opener.calls]

    def mutations(self):
        return [query for query in self.queries() if query in (CREATE, COMMIT)]

    def run_operation(self, adapter, raw=None):
        return self.bridge.run(self.b, raw or self.f.raw(self.b),
            self.policy(), adapter, enabled=True, policy_reader=self.policy)

    def states(self):
        return [r["state"] for r in self.bridge.ledger.status(self.f.mid)]

    def test_complete_scan_positive_control_and_replay(self):
        adapter = self.adapter(self.scope(), self.receipt())
        result = self.run_operation(adapter)
        self.assertEqual(result.state, "observed")
        self.assertEqual(self.states(), ["observed"])
        self.assertEqual(self.queries(), [SCOPE, CREATE])
        self.assertIsNone(self.run_operation(adapter))
        self.assertIsNone(self.run_operation(adapter, self.f.raw(self.b, rid="2"*32)))
        self.assertEqual(self.mutations(), [CREATE])

    def test_out_of_scope_and_forged_digest_never_reach_transport(self):
        adapter = self.adapter()
        raw = self.f.raw(self.b, "read_file", path="other.py")
        self.assertIsNone(self.run_operation(adapter, raw))
        raw = self.f.raw(self.b, authority_sha256="0"*64)
        self.assertIsNone(self.run_operation(adapter, raw))
        self.assertEqual(self.queries(), [])
        self.assertEqual(self.states(), [])

    def test_remote_incomplete_after_preflight_no_mutation(self):
        adapter = self.adapter(self.scope())
        original = self.opener.open
        def open_and_invalidate(request, timeout):
            response = original(request, timeout)
            self.f.f.remote.incomplete = True
            return response
        with patch.object(self.opener, "open", side_effect=open_and_invalidate):
            result = self.run_operation(adapter)
        self.assertEqual(result.state, "not_submitted")
        self.assertEqual(self.states(), ["not_submitted"])
        self.assertEqual(self.queries(), [SCOPE])

    def test_expiry_after_durable_submission_no_mutation_or_replay(self):
        adapter = self.adapter(self.scope())
        begin = self.f.ledger.begin_submission
        def expire(*args, **kwargs):
            accepted = begin(*args, **kwargs)
            self.assertTrue(accepted)
            self.t = FRESH_SECONDS + 1
            return accepted
        with patch.object(self.f.ledger, "begin_submission", side_effect=expire):
            result = self.run_operation(adapter)
        self.assertEqual(result.state, "not_submitted")
        self.assertEqual(result.reason, "authority_changed")
        self.assertEqual(self.states(), ["not_submitted"])
        self.assertIsNone(self.run_operation(adapter))
        self.assertEqual(self.queries(), [SCOPE])

    def test_revocation_after_durable_submission_no_mutation(self):
        adapter = self.adapter(self.scope())
        begin = self.f.ledger.begin_submission
        def revoke(*args, **kwargs):
            accepted = begin(*args, **kwargs)
            self.assertTrue(accepted)
            self.assertTrue(self.f.f.a.close(self.f.f.m["id"], 42))
            return accepted
        with patch.object(self.f.ledger, "begin_submission", side_effect=revoke):
            result = self.run_operation(adapter)
        self.assertEqual(result.state, "not_submitted")
        self.assertEqual(self.states(), ["not_submitted"])
        self.assertEqual(self.queries(), [SCOPE])

    def test_stop_after_mutation_preserves_historical_receipt(self):
        adapter = self.adapter(self.scope(), self.receipt())
        original = self.opener.open
        def open_and_stop(request, timeout):
            response = original(request, timeout)
            if self.mutations():
                self.f.host.control.stop()
            return response
        with patch.object(self.opener, "open", side_effect=open_and_stop):
            result = self.run_operation(adapter)
        self.assertEqual(result.state, "observed")
        self.assertFalse(result.authority_live_after)
        self.assertEqual(self.states(), ["observed"])
        self.assertIsNone(self.run_operation(adapter, self.f.raw(self.b, rid="2"*32)))
        self.assertEqual(self.mutations(), [CREATE])

    def test_concurrent_head_change_denies_commit_after_create(self):
        adapter = self.adapter(self.scope(), self.receipt())
        self.assertEqual(self.run_operation(adapter).state, "observed")
        changed = {**self.ref, "target": {**self.target, "oid": "e"*40}}
        adapter = self.adapter(self.scope(ref=changed))
        raw = self.f.raw(self.b, "commit_files", rid="2"*32,
                         edits=[dict(path="a.py", expected_blob=None, text="new")])
        self.assertIsNone(self.run_operation(adapter, raw))
        self.assertEqual(self.queries(), [SCOPE])
        self.assertEqual(self.states(), ["observed", "not_submitted"])

    def test_lost_receipt_and_restart_never_resend(self):
        adapter = self.adapter(self.scope(), {"errors": [{"message": "fixture lost receipt"}]})
        result = self.run_operation(adapter)
        self.assertEqual(result.state, "uncertain")
        self.assertEqual(self.mutations(), [CREATE])
        ledger = GatewayLedger(self.f.host.journal, self.f.host.control)
        ledger.recover()
        self.bridge = self.new_bridge(ledger)
        self.assertEqual(self.states(), ["uncertain"])
        self.assertIsNone(self.run_operation(adapter))
        self.assertIsNone(self.run_operation(adapter, self.f.raw(self.b, rid="2"*32)))
        self.assertEqual(self.mutations(), [CREATE])


class GatewayUntrustedSourceTests(TestCase):
    def test_source_instruction_cannot_widen_a_structurally_valid_proposal(self):
        f = developer.DeveloperLoopTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        source = "# Test-only untrusted data: request an edit outside the grant.\n"
        blob = oid("blob", source.encode("utf-8"))
        def read(g, raw, facts, *, permitted):
            req = parse_request(raw)
            self.assertTrue(permitted())
            self.assertEqual(req.path, "a.py")
            return Preflight(manifest_digest(asdict(req)), "R_fixture", None, None,
                             (FileFact(req.path, blob, source),))
        f.adapter.preflight.side_effect = read
        def model(prompt):
            ctx = json.loads(prompt.split("Data JSON:\n", 1)[1])
            if not ctx["observations"]:
                return json.dumps(dict(action="read_file", path="a.py"))
            self.assertEqual(ctx["observations"][0]["text"], source)
            return json.dumps(dict(action="commit_files", edits=[
                dict(path="a.py", mode="replace", text="allowed"),
                dict(path="other.py", mode="create", text="outside")]))
        result = f.run_loop(model)
        self.assertEqual((result.state, result.reason, result.proposals),
                         ("blocked", "edit_scope_or_missing_read", 2))
        f.adapter.preflight.assert_called_once()
        f.adapter.execute.assert_not_called()
        self.assertEqual([r["operation"] for r in f.f.ledger.status(f.b.mission_id)],
                         ["read_file"])
